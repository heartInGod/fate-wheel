"""进程内 Runner：用普通代码表达编排（依赖、并发、重试、超时、降级、并发闸、步骤落库），替代 Prefect 的 @flow / @task。

- StepSpec 描述一步：业务函数 fn(ctx, results)、超时、重试次数与退避、是否联网（net=1 闸）、是否调模型（llm=1 闸）、
  失败是否只降级（optional）、依赖哪些步骤。
- run(specs, ctx) 按 depends_on 并发执行：没有依赖关系的步骤同时开始；同步业务函数放进线程池（同一进程），不在事件循环里跑。
- 每一步的每次尝试写一行 job_steps（running → completed / failed / timeout / skipped / cancelled）。
- 超时只是「停止等待并记账」，不能强杀已经阻塞的线程：真正的兜底是各数据源的 HTTP 超时与 LLM client 超时。
  超时后线程若还卡在并发闸前排队，会在拿到闸后直接放弃，不再执行业务函数。
"""
from __future__ import annotations

import asyncio
import dataclasses
import datetime as dt
import json
import logging
import threading
from dataclasses import dataclass, field
from typing import Any, Callable

from fw import common as C

log = logging.getLogger("fw.flows")


@dataclass(frozen=True)
class RunContext:
    """一次运行的不可变上下文（代替 Prefect 的 runtime 对象）。守卫通过后 trade_date / slot / late 换成解析后的值。"""
    job: str
    run_id: str                   # 定时：fw-<job>-<计划时间>；手动：再加 -m<命令号>
    scheduled_at: dt.datetime     # 计划触发时间，不是实际开始时间
    trade_date: str | None = None
    slot: str | None = None       # intraday 的 HH:MM
    force: bool = False
    decide_llm: bool = True
    trigger: str = "manual"       # cron | catchup | watchdog | manual | console | signal（盯盘插入的盘中分析）
    attempt: int = 1              # 当前步骤第几次尝试（decide 重试时切备用模型）
    late: bool = False
    params: dict = field(default_factory=dict, compare=False)   # 作业专用参数（如选股的 codes / write）

    def with_(self, **kw) -> "RunContext":
        return dataclasses.replace(self, **kw)


@dataclass(frozen=True)
class StepSpec:
    name: str
    fn: Callable[[RunContext, dict], Any]
    timeout_s: float
    retries: int = 0
    delays: tuple = ()            # 第 i 次重试前等待的秒数，不够长时沿用最后一个
    net: bool = False             # 受 net=1 闸约束（采集、检索）
    llm: bool = False             # 受 llm=1 闸约束（模型决策）
    optional: bool = False        # 失败只降级：结果记为 {"ok": False, "error": ..., "degraded": True}，下游继续
    depends_on: tuple = ()


class StepFailed(RuntimeError):
    def __init__(self, step: str, error: str):
        super().__init__(f"{step}: {error}")
        self.step, self.error = step, error


class StepTimeout(Exception):
    pass


class _Abandoned(Exception):
    """超时后才拿到并发闸：不再执行业务函数。"""


# 进程内并发闸（与旧 Prefect 全局并发 net=1 一致；llm=1 避免并发调用压垮额度）
GATES = {"net": threading.BoundedSemaphore(1), "llm": threading.BoundedSemaphore(1)}


def _summary(obj, limit=800) -> str | None:
    if obj is None:
        return None
    try:
        s = json.dumps(obj, ensure_ascii=False, default=str)
    except Exception:  # noqa: BLE001
        s = str(obj)
    return s[:limit]


class StepRecorder:
    """job_steps 落库；写库失败只记日志，不影响运行。"""

    def _exec(self, sql, args):
        try:
            from fw.store import db
            with db.session() as conn:
                conn.execute(sql, args)
        except Exception as e:  # noqa: BLE001
            log.warning("job_steps 写入失败：%s", e)

    def start(self, run_id, step, attempt, timeout_s):
        self._exec("INSERT OR REPLACE INTO job_steps(run_id, step, attempt, status, started_at, timeout_s) VALUES (?,?,?,?,?,?)",
                   (run_id, step, attempt, "running", C.iso(), int(timeout_s)))

    def end(self, run_id, step, attempt, status, error=None, summary=None):
        self._exec("UPDATE job_steps SET status=?, ended_at=?, error=?, summary=? WHERE run_id=? AND step=? AND attempt=?",
                   (status, C.iso(), (error or None) and str(error)[:1000], summary, run_id, step, attempt))

    def skip(self, run_id, step, why):
        self._exec("INSERT OR REPLACE INTO job_steps(run_id, step, attempt, status, started_at, ended_at, error) "
                   "VALUES (?,?,0,'skipped',?,?,?)", (run_id, step, C.iso(), C.iso(), why))


def _call(spec: StepSpec, ctx: RunContext, results: dict, cancel: threading.Event):
    """线程里执行：先拿并发闸（每秒检查一次是否已超时放弃），再跑业务函数。"""
    held = []
    try:
        for name in ("net", "llm"):
            if getattr(spec, name):
                gate = GATES[name]
                while not gate.acquire(timeout=1):
                    if cancel.is_set():
                        raise _Abandoned()
                held.append(gate)
        if cancel.is_set():
            raise _Abandoned()
        return spec.fn(ctx, results)
    finally:
        for gate in reversed(held):
            gate.release()


async def _attempt(spec: StepSpec, ctx: RunContext, results: dict):
    cancel = threading.Event()
    fut = asyncio.get_running_loop().run_in_executor(None, _call, spec, ctx, results, cancel)
    try:
        done, _ = await asyncio.wait({fut}, timeout=spec.timeout_s)
    except asyncio.CancelledError:
        cancel.set()
        fut.cancel()
        raise
    if not done:
        cancel.set()
        fut.cancel()
        raise StepTimeout()
    return fut.result()


def _delay(spec: StepSpec, i: int) -> float:
    return float(spec.delays[min(i - 1, len(spec.delays) - 1)]) if spec.delays else 0.0


async def run_step(spec: StepSpec, ctx: RunContext, results: dict, rec: StepRecorder):
    n = spec.retries + 1
    err = ""
    for i in range(1, n + 1):
        rec.start(ctx.run_id, spec.name, i, spec.timeout_s)
        try:
            out = await _attempt(spec, ctx.with_(attempt=i), results)
        except asyncio.CancelledError:
            rec.end(ctx.run_id, spec.name, i, "cancelled", "运行被取消（作业超时或后台停止）")
            raise
        except StepTimeout:
            status, err = "timeout", f"超时（{spec.timeout_s:g}s）"
        except Exception as e:  # noqa: BLE001
            status, err = "failed", f"{type(e).__name__}: {e}"
        else:
            rec.end(ctx.run_id, spec.name, i, "completed", summary=_summary(out))
            return out
        rec.end(ctx.run_id, spec.name, i, status, err)
        log.warning("%s %s 第 %d/%d 次失败：%s", ctx.job, spec.name, i, n, err[:300])
        if i < n:
            await asyncio.sleep(_delay(spec, i))
    raise StepFailed(spec.name, err)


def _check_graph(specs: list[StepSpec], known: set):
    names = [s.name for s in specs]
    if len(set(names)) != len(names):
        raise ValueError(f"步骤名重复：{names}")
    by = {s.name: s for s in specs}
    for s in specs:
        bad = [d for d in s.depends_on if d not in by and d not in known]
        if bad:
            raise ValueError(f"{s.name} 依赖未知步骤 {bad}")
    state = {}

    def visit(n, path):
        if state.get(n) == 1:
            raise ValueError(f"步骤依赖有环：{' → '.join(path + [n])}")
        if state.get(n) == 2 or n not in by:
            return
        state[n] = 1
        for d in by[n].depends_on:
            visit(d, path + [n])
        state[n] = 2
    for n in names:
        visit(n, [])


async def run(specs: list[StepSpec], ctx: RunContext, results: dict | None = None, rec: StepRecorder | None = None) -> dict:
    """执行一组步骤，返回 {步骤名: 结果}。必需步骤失败时其下游记为 skipped，其余已开始的步骤照常跑完，最后抛 StepFailed。
    results 传入已有结果（例如前一阶段的输出），可被 depends_on 引用。"""
    rec = rec or StepRecorder()
    results = dict(results or {})
    _check_graph(specs, set(results))
    failed: dict[str, StepFailed] = {}
    skipped: set[str] = set()
    tasks: dict[str, asyncio.Task] = {}

    async def go(s: StepSpec):
        for d in s.depends_on:
            if d in tasks:
                await asyncio.wait({tasks[d]})
            if d in failed or d in skipped:
                skipped.add(s.name)
                rec.skip(ctx.run_id, s.name, f"上游 {d} {'失败' if d in failed else '未执行'}")
                return
        try:
            results[s.name] = await run_step(s, ctx, results, rec)
        except StepFailed as e:
            if s.optional:
                log.warning("%s %s 失败，按降级继续：%s", ctx.job, s.name, e.error[:200])
                results[s.name] = {"ok": False, "error": e.error[:300], "degraded": True}
            else:
                failed[s.name] = e

    for s in specs:
        tasks[s.name] = asyncio.ensure_future(go(s))
    try:
        await asyncio.gather(*tasks.values())
    except asyncio.CancelledError:
        for t in tasks.values():
            t.cancel()
        await asyncio.gather(*tasks.values(), return_exceptions=True)
        raise
    for s in specs:
        if s.name in failed:
            raise failed[s.name]
    return results


async def sleep_until(ctx: RunContext, hm: str) -> float:
    """业务日期是今天且还没到 hm 时，异步等待到 hm（不占线程）。返回等待秒数。"""
    target = C.now().replace(hour=int(hm[:2]), minute=int(hm[3:5]), second=0, microsecond=0)
    if ctx.trade_date != C.today_str() or C.now() >= target:
        return 0.0
    secs = (target - C.now()).total_seconds()
    log.info("%s 等待到 %s 再决策（%.0f 秒）", ctx.job, hm, secs)
    await asyncio.sleep(max(0.0, secs))
    return secs
