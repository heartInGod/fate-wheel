"""五个流程（premarket / intraday / close / weekly / maintenance）+ premarket_watchdog（开盘前补触发）。

只做编排：步骤顺序、依赖、重试、超时、并发闸、降级，用 fw.flows.runner 的 StepSpec 表达；
业务逻辑在 fw.collectors / fw.compute / fw.agent / fw.jobs。每个流程是 async 函数 run_xxx(ctx) → dict，
由 fw-daemon 按 fw.flows.schedule 的调度表调用，也可用 `fw ctl run <作业> --local` 在命令行进程里直接跑。
联网步骤 net=True（进程内 net=1，覆盖采集与检索）；模型决策 llm=True（llm=1）。
"""
from __future__ import annotations

import asyncio
import logging

from fw import common as C
from fw.flows import runner
from fw.flows.common import deadline_guard, mirror_end, mirror_start, sched_log
from fw.flows.runner import RunContext, StepSpec


def _log():
    return logging.getLogger("fw.flows")


# ================================================================ 步骤（业务函数的薄包装：fn(ctx, 上游结果)）

def sync_ledger(ctx, r) -> dict:
    """台账本身就在 fw.db；这里只把仍是文件的 thesis.json / 旧 signals jsonl 同步进库，并对账。"""
    from fw.store import ledger
    res = ledger.import_files(by="flow")
    rec = ledger.reconcile()
    if not rec["ok"]:
        _log().warning("台账对账有差异：%s", rec["issues"][:5])
    return {**res, "reconcile_ok": rec["ok"], "issues": len(rec["issues"])}


def collect_overnight(ctx, r) -> dict:
    from fw import collectors
    return collectors.collect_overnight(ctx.trade_date, ctx.run_id)


def sync_archives(ctx, r) -> dict:
    from fw import collectors
    return collectors.sync_archives(ctx.trade_date, ctx.run_id)


def collect_main(ctx, r) -> dict:
    from fw import collectors
    return collectors.collect_main(ctx.trade_date, ctx.run_id)


def compute_premarket(ctx, r) -> dict:
    from fw import compute
    return compute.compute_premarket(ctx.trade_date, ctx.run_id)


def research_digest(ctx, r) -> dict:
    from fw.agent import research
    return research.research_digest(ctx.trade_date, ctx.run_id)


def data_gate(ctx, r) -> dict:
    """关键数据缺失 → 抛异常，下游（上下文、决策）不执行。"""
    from fw import compute
    return compute.data_gate(ctx.trade_date, ctx.run_id)


def build_context(task: str):
    def fn(ctx, r) -> dict:
        from fw.agent import context
        return context.build(ctx.trade_date, task, ctx.slot, late=ctx.late, research=r.get("research_digest"),
                             job_run_id=ctx.run_id, monitor=ctx.params.get("monitor"))
    return fn


def decide(task: str, slot_from_ctx: bool = True):
    """第 1 次用默认模型；重试（第 2 次尝试）时换备用模型。"""
    def fn(ctx, r) -> dict:
        from fw.agent import tasks
        from fw.llm import config as LC
        ref = "fallback" if ctx.attempt > 1 and LC.ready("fallback")[0] else None
        return tasks.decide(ctx.trade_date, task, ctx.slot if slot_from_ctx else None, run_id=ctx.run_id, late=ctx.late,
                            model_ref=ref)
    return fn


def collect_intraday(slot: str | None = None):
    def fn(ctx, r) -> dict:
        from fw import collectors
        return collectors.collect_intraday(ctx.trade_date, slot or ctx.slot, ctx.run_id)
    return fn


def compute_intraday(ctx, r) -> dict:
    from fw import compute
    from fw.daily import DailyPack
    from fw.store import db
    d, slot = ctx.trade_date, ctx.slot
    with db.session() as conn:
        seen = {(x["code"], x["type"]): x["price"] for x in db.rows(
            conn, "SELECT code, type, price FROM triggers WHERE trade_date=? AND source='fw' ORDER BY created_at", (d,))}
    res = compute.compute_intraday(d, slot, ctx.run_id, seen)
    doc = DailyPack(d).read(f"compute/triggers_{slot.replace(':', '')}.json") or {}
    with db.session() as conn:
        for t in doc.get("triggers") or []:
            conn.execute("INSERT OR REPLACE INTO triggers(id, trade_date, slot, code, rule, type, direction, price, detail, ev_json, "
                         "source, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                         (t["id"], d, slot, t["code"], t["rule"], t.get("type"), {"buy_side": 1, "up": 1, "sell_side": -1, "down": -1}.get(t["direction"], 0),
                          t.get("price"), "；".join(t.get("evidence") or [])[:1000], C.dumps(t.get("ev"), None), "fw", C.iso()))
    return res


def evaluate_advices(ctx, r) -> dict:
    from fw import jobs
    return jobs.evaluate_advices(ctx.trade_date, "15:05")


def monitor_eval(ctx, r) -> dict:
    """回填当天盯盘事件之后 30 分钟 / 收盘的涨跌（校准 config/monitor.json 阈值用）。"""
    from fw import monitor
    return monitor.evaluate(ctx.trade_date)


def legacy_close(ctx, r) -> dict:
    from fw import jobs
    return jobs.legacy_close(ctx.trade_date)


def build_review_context(task: str):
    def fn(ctx, r) -> dict:
        from fw import jobs
        return jobs.build_review_context(ctx.trade_date, task)
    return fn


def legacy_core_review(ctx, r) -> dict:
    from fw import jobs
    return jobs.legacy_core_review(ctx.trade_date)


def maintenance_job(ctx, r) -> dict:
    from fw import jobs
    return jobs.maintenance(ctx.trade_date)


def cleanup_runs(ctx, r, keep_days: int = 90) -> dict:
    """删除 90 天前的运行记录（job_runs / job_steps / 已结束的 job_commands），防止 fw.db 膨胀。"""
    import datetime as dt
    from fw.store import db
    cut = (C.now() - dt.timedelta(days=keep_days)).isoformat(timespec="seconds")
    with db.session() as conn:
        return {"job_runs": conn.execute("DELETE FROM job_runs WHERE started_at < ?", (cut,)).rowcount,
                "job_steps": conn.execute("DELETE FROM job_steps WHERE started_at < ?", (cut,)).rowcount,
                "job_commands": conn.execute("DELETE FROM job_commands WHERE status IN ('done', 'failed') AND created_at < ?",
                                             (cut,)).rowcount}


# ================================================================ 步骤表（重试 / 超时 / 并发参数与旧 Prefect task 一致）

COLLECT = dict(retries=2, delays=(60, 180), net=True)
SYNC = StepSpec("sync_ledger", sync_ledger, timeout_s=300, retries=1, delays=(30,))


def DECIDE(task: str, after: str, slot_from_ctx: bool = True) -> StepSpec:  # noqa: N802
    return StepSpec("decide", decide(task, slot_from_ctx), timeout_s=1500, retries=1, delays=(30,), llm=True, depends_on=(after,))


PREMARKET_PREPARE = [
    SYNC,
    StepSpec("collect_overnight", collect_overnight, timeout_s=1200, depends_on=("sync_ledger",), **COLLECT),
    StepSpec("sync_archives", sync_archives, timeout_s=1800, depends_on=("sync_ledger",), **COLLECT),
    StepSpec("collect_main", collect_main, timeout_s=1800, depends_on=("collect_overnight",), **COLLECT),   # 读隔夜商品数据
    StepSpec("compute_premarket", compute_premarket, timeout_s=900,
             depends_on=("collect_overnight", "sync_archives", "collect_main")),
    StepSpec("research_digest", research_digest, timeout_s=2400, net=True, optional=True, depends_on=("compute_premarket",)),
    StepSpec("data_gate", data_gate, timeout_s=120, depends_on=("compute_premarket",)),
    StepSpec("build_context", build_context("premarket"), timeout_s=300, depends_on=("data_gate", "research_digest")),
]

INTRADAY = [
    SYNC,
    StepSpec("collect_intraday", collect_intraday(), timeout_s=420, retries=1, delays=(20,), net=True, depends_on=("sync_ledger",)),
    StepSpec("compute_intraday", compute_intraday, timeout_s=300, depends_on=("collect_intraday",)),
    StepSpec("build_context", build_context("intraday"), timeout_s=300, depends_on=("compute_intraday",)),
]

CLOSE = [
    StepSpec("collect_intraday", collect_intraday("15:05"), timeout_s=420, retries=1, delays=(20,), net=True),
    StepSpec("evaluate_advices", evaluate_advices, timeout_s=600, depends_on=("collect_intraday",)),
    StepSpec("monitor_eval", monitor_eval, timeout_s=300, optional=True),
    StepSpec("legacy_close", legacy_close, timeout_s=3600, depends_on=("evaluate_advices",)),
    StepSpec("build_review_context", build_review_context("review"), timeout_s=300, depends_on=("legacy_close",)),
]

WEEKLY = [
    StepSpec("legacy_core_review", legacy_core_review, timeout_s=3600),
    StepSpec("build_review_context", build_review_context("weekly"), timeout_s=300, depends_on=("legacy_core_review",)),
]

MAINTENANCE = [
    StepSpec("maintenance_job", maintenance_job, timeout_s=1800),
    StepSpec("cleanup_runs", cleanup_runs, timeout_s=600),
]


# ================================================================ 公共

async def guard(ctx: RunContext, flow: str | None = None):
    """守卫在线程里跑（交易日判断可能查行情接口），返回 (Guard, 解析后的 ctx)。"""
    g = await asyncio.to_thread(deadline_guard, flow or ctx.job, ctx.trade_date, ctx.slot, ctx.force, None, ctx)
    return g, ctx.with_(trade_date=g.trade_date, slot=g.slot, late=g.late, run_id=g.run_id)


async def skip(g) -> dict:
    await asyncio.to_thread(mirror_end, g, "skipped", g.reason)
    _log().info("跳过 %s %s：%s", g.flow, g.trade_date, g.reason)
    return {"skipped": g.reason, "guard": g.checks}


async def finish(g, out: dict, keys=None, degraded=None) -> dict:
    summary = {k: v for k, v in out.items() if keys is None or k in keys}
    await asyncio.to_thread(mirror_end, g, "completed", summary, degraded)
    return out


# ================================================================ 流程

async def run_premarket(ctx: RunContext) -> dict:
    """采集 → 计算 → 数据门 → 上下文（准备阶段）→ 等到 decide_not_before → 决策。
    准备阶段完成后 job_runs.phase=decide：进程在等待期间重启，补跑同一 run_id 时只跑决策，不重复采集。"""
    from fw.store import db, records
    g, ctx = await guard(ctx, "premarket")
    if g.skip:
        return await skip(g)

    def start():
        with db.session() as conn:
            phase = records.run_phase(conn, ctx.run_id)
        mirror_start(g)
        if phase != "decide":
            with db.session() as conn:
                records.run_phase(conn, ctx.run_id, "prepare")
        return phase

    def mark_decide():
        with db.session() as conn:
            records.run_phase(conn, ctx.run_id, "decide")

    phase = await asyncio.to_thread(start)
    out = {"trade_date": ctx.trade_date, "late": g.late}
    gate = {}
    if phase == "decide":
        out["resumed"] = "准备阶段已在上次运行完成，只补跑决策"
        sched_log(f"premarket {ctx.trade_date} 准备阶段已完成（{ctx.run_id}），只补跑决策")
    else:
        r = await runner.run(PREMARKET_PREPARE, ctx)
        gate, research = r["data_gate"], r["research_digest"] or {}
        out.update(gate=gate, context=r["build_context"],
                   research={"ok": research.get("ok"), "n": research.get("n"), "n_ok": research.get("n_ok")})
        await asyncio.to_thread(mark_decide)
    if ctx.decide_llm:
        await runner.sleep_until(ctx, C.system_config().get("decide_not_before", "08:45"))
        r = await runner.run([DECIDE("premarket", "build_context")], ctx, {"build_context": out.get("context")})
        out["decision"] = r["decide"]
    return await finish(g, out, ("late", "decision", "research", "resumed"), (gate or {}).get("degraded"))


async def run_intraday(ctx: RunContext) -> dict:
    """每个时点都调用 LLM（v0.2：触发器只是信号属性，不再由「有无新触发」决定是否决策）。"""
    g, ctx = await guard(ctx, "intraday")
    if g.skip:
        return await skip(g)
    await asyncio.to_thread(mirror_start, g)
    specs = INTRADAY + ([DECIDE("intraday", "build_context")] if ctx.decide_llm else [])
    r = await runner.run(specs, ctx)
    out = {"slot": ctx.slot, "triggers": r["compute_intraday"], "context": r["build_context"]}
    if ctx.decide_llm:
        out["decision"] = r["decide"]
    return await finish(g, out)


async def run_close(ctx: RunContext) -> dict:
    g, ctx = await guard(ctx, "close")
    if g.skip:
        return await skip(g)
    await asyncio.to_thread(mirror_start, g)
    specs = CLOSE + ([DECIDE("review", "build_review_context", slot_from_ctx=False)] if ctx.decide_llm else [])
    r = await runner.run(specs, ctx)
    out = {"evaluate": r["evaluate_advices"], "legacy": r["legacy_close"], "context": r["build_review_context"]}
    if ctx.decide_llm:
        out["review"] = r["decide"]
    return await finish(g, out)


async def run_weekly(ctx: RunContext) -> dict:
    g, ctx = await guard(ctx, "weekly")
    if g.skip:
        return await skip(g)
    await asyncio.to_thread(mirror_start, g)
    specs = WEEKLY + ([DECIDE("weekly", "build_review_context", slot_from_ctx=False)] if ctx.decide_llm else [])
    r = await runner.run(specs, ctx)
    out = {"core_review": r["legacy_core_review"], "context": r["build_review_context"]}
    if ctx.decide_llm:
        out["weekly"] = r["decide"]
    return await finish(g, out)


async def run_maintenance(ctx: RunContext) -> dict:
    g, ctx = await guard(ctx, "maintenance")
    if g.skip:
        return await skip(g)
    await asyncio.to_thread(mirror_start, g)
    r = await runner.run(MAINTENANCE, ctx)
    return await finish(g, {"maintenance": r["maintenance_job"], "cleanup": r["cleanup_runs"]})


async def run_watchdog(ctx: RunContext) -> dict:
    """开盘前兜底：今天没有 premarket 运行记录（或已失败 / 跳过 / 崩溃）就往命令队列放一条盘前运行，后台一秒内执行。
    交易日 / 截止 09:20 / 「今天还没有盘前运行记录」都由守卫规则（config/guards.json）判断。"""
    g, ctx = await guard(ctx, "premarket_watchdog")
    if g.skip:
        return {"skipped": g.reason, "guard": g.checks}
    d = ctx.trade_date
    from fw import control
    from fw.agent import output
    cid = await asyncio.to_thread(control.enqueue, "premarket", "run", {"trade_date": d, "trigger": "watchdog"})
    sched_log(f"premarket_watchdog：{d} 没有盘前运行记录，已补触发（命令 {cid}）")
    await asyncio.to_thread(output.alert, "盘前补触发", f"{d} 到 {C.now().strftime('%H:%M')} 仍没有盘前运行记录，已主动触发一次", d,
                            None, f"watchdog-{d}")
    return {"triggered": cid}
