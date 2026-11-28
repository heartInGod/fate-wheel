"""五个 flow（premarket / intraday / close / weekly / maintenance）+ premarket_watchdog（开盘前补触发）。

只做编排：调用顺序、依赖、重试、超时、并发、降级。业务逻辑在 fw.collectors / fw.compute / fw.agent / fw.jobs。
联网 task 用全局并发 net=1（等同旧 fetch.lock；需先 `prefect gcl create net --limit 1`，不存在时不限流）。
"""
from __future__ import annotations

import os
import sys
import time

# worker 按文件路径加载本模块（entrypoint=src/fw/flows/flows.py），此时 src/ 不在 sys.path
_SRC = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

import fw  # noqa: E402,F401  同时把旧代码目录加入 sys.path
from prefect import flow, get_run_logger, task
from prefect.concurrency.sync import concurrency

from fw import common as C
from fw.flows.common import deadline_guard, mirror_end, mirror_start, on_flow_failure, sched_log


def _log():
    try:
        return get_run_logger()
    except Exception:  # noqa: BLE001
        import logging
        return logging.getLogger("fw.flows")


def _net():
    return concurrency("net", occupy=1, strict=False)


# ================================================================ tasks

@task(name="sync_ledger", retries=1, retry_delay_seconds=30, timeout_seconds=300)
def sync_ledger() -> dict:
    from fw.store import ledger
    if ledger.ledger_source() != "csv":
        return {"skipped": "ledger_source=sqlite"}
    res = ledger.import_all(by="flow")
    rec = ledger.reconcile()
    if not rec["ok"]:
        _log().warning("台账对账有差异：%s", rec["issues"][:5])
    return {**res, "reconcile_ok": rec["ok"], "issues": len(rec["issues"])}


@task(name="collect_overnight", retries=2, retry_delay_seconds=[60, 180], timeout_seconds=1200, tags=["collect"])
def collect_overnight(d: str, run_id: str) -> dict:
    from fw import collectors
    with _net():
        return collectors.collect_overnight(d, run_id)


@task(name="sync_archives", retries=2, retry_delay_seconds=[60, 180], timeout_seconds=1800, tags=["collect"])
def sync_archives(d: str, run_id: str) -> dict:
    from fw import collectors
    with _net():
        return collectors.sync_archives(d, run_id)


@task(name="collect_main", retries=2, retry_delay_seconds=[60, 180], timeout_seconds=1800, tags=["collect"])
def collect_main(d: str, run_id: str, _after=None) -> dict:
    from fw import collectors
    with _net():
        return collectors.collect_main(d, run_id)


@task(name="compute_premarket", retries=0, timeout_seconds=900)
def compute_premarket(d: str, run_id: str, _after=None) -> dict:
    from fw import compute
    return compute.compute_premarket(d, run_id)


@task(name="research_digest", retries=0, timeout_seconds=2400, tags=["research"])
def research_digest(d: str, run_id: str, _after=None) -> dict:
    from fw.agent import research
    with _net():
        return research.research_digest(d, run_id)


@task(name="data_gate", retries=0, timeout_seconds=120)
def data_gate(d: str, run_id: str, _after=None) -> dict:
    from fw import compute
    return compute.data_gate(d, run_id)


@task(name="build_context", retries=0, timeout_seconds=300)
def build_context(d: str, task_: str, slot: str | None, late: bool, research: dict | None, run_id: str, _after=None) -> dict:
    from fw.agent import context
    return context.build(d, task_, slot, late=late, research=research, job_run_id=run_id)


@task(name="decide", retries=1, retry_delay_seconds=30, timeout_seconds=1500, tags=["llm"])
def decide(d: str, task_: str, slot: str | None, late: bool, run_id: str, _after=None) -> dict:
    """第 1 次用默认模型；重试（Prefect task retry）时换备用模型。"""
    from fw.agent import tasks
    from fw.llm import config as LC
    from prefect.runtime import task_run
    attempt = int(getattr(task_run, "run_count", 1) or 1)
    ref = "fallback" if attempt > 1 and LC.ready("fallback")[0] else None
    return tasks.decide(d, task_, slot, run_id=run_id, late=late, model_ref=ref)


@task(name="collect_intraday", retries=1, retry_delay_seconds=20, timeout_seconds=420, tags=["collect"])
def collect_intraday(d: str, slot: str, run_id: str) -> dict:
    from fw import collectors
    with _net():
        return collectors.collect_intraday(d, slot, run_id)


@task(name="compute_intraday", retries=0, timeout_seconds=300)
def compute_intraday(d: str, slot: str, run_id: str, _after=None) -> dict:
    from fw import compute
    from fw.store import db
    with db.session() as conn:
        seen = {(r["code"], r["type"]): r["price"] for r in db.rows(
            conn, "SELECT code, type, price FROM triggers WHERE trade_date=? AND source='fw' ORDER BY created_at", (d,))}
    res = compute.compute_intraday(d, slot, run_id, seen)
    from fw.daily import DailyPack
    doc = DailyPack(d).read(f"compute/triggers_{slot.replace(':', '')}.json") or {}
    with db.session() as conn:
        for t in doc.get("triggers") or []:
            conn.execute("INSERT OR REPLACE INTO triggers(id, trade_date, slot, code, rule, type, direction, price, detail, ev_json, "
                         "source, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                         (t["id"], d, slot, t["code"], t["rule"], t.get("type"), {"buy_side": 1, "up": 1, "sell_side": -1, "down": -1}.get(t["direction"], 0),
                          t.get("price"), "；".join(t.get("evidence") or [])[:1000], C.dumps(t.get("ev"), None), "fw", C.iso()))
    return res


@task(name="intraday_quiet_log", retries=0, timeout_seconds=60)
def intraday_quiet_log(d: str, slot: str, info: dict) -> str:
    """无新触发：不调 LLM，由代码写一段模板日志。"""
    from fw.agent import output
    output.append_log(d, f"\n## {slot} 盘中分析（新系统{'·影子' if C.is_shadow() else ''}）\n- 结论：无新触发（规则触发 {info.get('triggers', 0)} 条，"
                         f"均为当日已出现过的）\n- 通知：未发送（无新信号）\n")
    return "quiet"


@task(name="evaluate_advices", retries=0, timeout_seconds=600)
def evaluate_advices(d: str, _after=None) -> dict:
    from fw import jobs
    return jobs.evaluate_advices(d, "15:05")


@task(name="legacy_close", retries=0, timeout_seconds=3600)
def legacy_close(d: str, _after=None) -> dict:
    from fw import jobs
    return jobs.legacy_close(d)


@task(name="build_review_context", retries=0, timeout_seconds=300)
def build_review_context(d: str, task_: str, _after=None) -> dict:
    from fw import jobs
    return jobs.build_review_context(d, task_)


@task(name="legacy_core_review", retries=0, timeout_seconds=3600)
def legacy_core_review(d: str) -> dict:
    from fw import jobs
    return jobs.legacy_core_review(d)


@task(name="maintenance_job", retries=0, timeout_seconds=1800)
def maintenance_job(d: str) -> dict:
    from fw import jobs
    return jobs.maintenance(d)


@task(name="cleanup_prefect_runs", retries=0, timeout_seconds=600)
def cleanup_prefect_runs(keep_days: int = 90) -> dict:
    """删除 90 天前的 Prefect 运行记录，防止 prefect.db 膨胀。"""
    import asyncio
    import datetime as dt
    from prefect.client.orchestration import get_client
    from prefect.client.schemas.filters import FlowRunFilter, FlowRunFilterStartTime

    async def run():
        cut = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=keep_days)
        n = 0
        async with get_client() as client:
            while True:
                runs = await client.read_flow_runs(flow_run_filter=FlowRunFilter(start_time=FlowRunFilterStartTime(before_=cut)), limit=200)
                if not runs:
                    break
                for r in runs:
                    await client.delete_flow_run(r.id)
                    n += 1
        return n
    try:
        return {"deleted": asyncio.run(run())}
    except Exception as e:  # noqa: BLE001
        return {"error": str(e)[:200]}


def _skip(g):
    mirror_end(g, "skipped", g.reason)
    _log().info("跳过 %s %s：%s", g.flow, g.trade_date, g.reason)
    return {"skipped": g.reason}


def _wait_until(d: str, hm: str):
    target = C.now().replace(hour=int(hm[:2]), minute=int(hm[3:5]), second=0, microsecond=0)
    if d == C.today_str() and C.now() < target:
        secs = (target - C.now()).total_seconds()
        _log().info("等待到 %s 再决策（%.0f 秒）", hm, secs)
        time.sleep(max(0, secs))


# ================================================================ flows

@flow(name="premarket", retries=0, timeout_seconds=3 * 3600, on_failure=[on_flow_failure], on_crashed=[on_flow_failure])
def premarket(trade_date: str | None = None, force: bool = False, decide_llm: bool = True) -> dict:
    g = deadline_guard("premarket", trade_date, force=force)
    if g.skip:
        return _skip(g)
    mirror_start(g)
    d, rid = g.trade_date, g.run_id
    sync_ledger()                                                   # 同步执行完成后才提交采集
    a = collect_overnight.submit(d, rid)
    b = sync_archives.submit(d, rid)
    c = collect_main.submit(d, rid, _after=a)                       # 读隔夜商品数据，依赖 a
    comp = compute_premarket(d, rid, _after=[a.result(), b.result(), c.result()])
    r = research_digest.submit(d, rid, _after=comp)
    gate = data_gate(d, rid, _after=comp)                           # 关键数据缺失 → 抛异常，下游不执行
    rres = r.result(raise_on_failure=False)
    research = rres if isinstance(rres, dict) else {"ok": False, "items": [], "error": str(rres)[:200]}
    ctx = build_context(d, "premarket", None, g.late, research, rid, _after=gate)
    out = {"trade_date": d, "late": g.late, "gate": gate, "context": ctx,
           "research": {"ok": research.get("ok"), "n": research.get("n"), "n_ok": research.get("n_ok")}}
    if decide_llm:
        _wait_until(d, C.system_config().get("decide_not_before", "08:45"))
        out["decision"] = decide(d, "premarket", None, g.late, rid, _after=ctx)
    mirror_end(g, "completed", {k: v for k, v in out.items() if k in ("late", "decision", "research")}, gate.get("degraded"))
    return out


@flow(name="intraday", retries=0, timeout_seconds=600, on_failure=[on_flow_failure], on_crashed=[on_flow_failure])
def intraday(slot: str | None = None, trade_date: str | None = None, force: bool = False, decide_llm: bool = True) -> dict:
    g = deadline_guard("intraday", trade_date, slot, force=force)
    if g.skip:
        return _skip(g)
    mirror_start(g)
    d, s, rid = g.trade_date, g.slot, g.run_id
    sync_ledger()
    snap = collect_intraday(d, s, rid)
    comp = compute_intraday(d, s, rid, _after=snap)
    out = {"slot": s, "triggers": comp}
    if comp.get("new"):
        ctx = build_context(d, "intraday", s, g.late, None, rid, _after=comp)
        if decide_llm:
            out["decision"] = decide(d, "intraday", s, g.late, rid, _after=ctx)
    else:
        out["decision"] = intraday_quiet_log(d, s, comp)
    mirror_end(g, "completed", out)
    return out


@flow(name="close", retries=0, timeout_seconds=3 * 3600, on_failure=[on_flow_failure], on_crashed=[on_flow_failure])
def close(trade_date: str | None = None, force: bool = False, decide_llm: bool = True) -> dict:
    g = deadline_guard("close", trade_date, force=force)
    if g.skip:
        return _skip(g)
    mirror_start(g)
    d, rid = g.trade_date, g.run_id
    snap = collect_intraday(d, "15:05", rid)
    ev = evaluate_advices(d, _after=snap)
    legacy = legacy_close(d, _after=ev)
    ctx = build_review_context(d, "review", _after=legacy)
    out = {"evaluate": ev, "legacy": legacy, "context": ctx}
    if decide_llm:
        out["review"] = decide(d, "review", None, g.late, rid, _after=ctx)
    mirror_end(g, "completed", out)
    return out


@flow(name="weekly", retries=0, timeout_seconds=3 * 3600, on_failure=[on_flow_failure], on_crashed=[on_flow_failure])
def weekly(trade_date: str | None = None, force: bool = False, decide_llm: bool = True) -> dict:
    from fw import jobs
    g = deadline_guard("weekly", trade_date, force=force)
    if g.skip:
        return _skip(g)
    if not force and not jobs.is_last_trading_day_of_week(g.trade_date):
        g.reason = "不是本周最后一个交易日"
        return _skip(g)
    mirror_start(g)
    d, rid = g.trade_date, g.run_id
    core = legacy_core_review(d)
    ctx = build_review_context(d, "weekly", _after=core)
    out = {"core_review": core, "context": ctx}
    if decide_llm:
        out["weekly"] = decide(d, "weekly", None, g.late, rid, _after=ctx)
    mirror_end(g, "completed", out)
    return out


@flow(name="maintenance", retries=0, timeout_seconds=3600, on_failure=[on_flow_failure], on_crashed=[on_flow_failure])
def maintenance(trade_date: str | None = None, force: bool = False) -> dict:
    g = deadline_guard("maintenance", trade_date, force=force)
    if g.skip:
        return _skip(g)
    mirror_start(g)
    out = {"maintenance": maintenance_job(g.trade_date), "prefect": cleanup_prefect_runs()}
    mirror_end(g, "completed", out)
    return out


@flow(name="premarket_watchdog", retries=0, timeout_seconds=300)
def premarket_watchdog(trade_date: str | None = None) -> dict:
    """开盘前兜底（与框架的补跑行为无关）：今天没有 premarket 运行记录（或已失败/跳过）就主动触发一次。"""
    from fw.flows.common import is_trading_day
    from fw.store import db, records
    d = C.norm_date(trade_date) if trade_date else C.today_str()
    ok, why = is_trading_day(d)
    if not ok:
        return {"skipped": why}
    with db.session() as conn:
        runs = records.runs_on(conn, d, "premarket")
    live = [r for r in runs if r["status"] in ("running", "completed")]
    if live:
        return {"ok": f"premarket 已有运行记录（{live[-1]['status']}）"}
    from prefect.deployments import run_deployment
    fr = run_deployment("premarket/premarket", parameters={"trade_date": d}, timeout=0)
    sched_log(f"premarket_watchdog：{d} 没有盘前运行记录，已补触发 {getattr(fr, 'id', '')}")
    from fw.agent import output
    output.alert("盘前补触发", f"{d} 到 {C.now().strftime('%H:%M')} 仍没有盘前运行记录，已主动触发一次", d,
                 dedup_key=f"watchdog-{d}")
    return {"triggered": str(getattr(fr, "id", ""))}
