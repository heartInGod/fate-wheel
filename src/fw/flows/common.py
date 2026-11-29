"""flow 公共部分：交易日/时点解析、截止时间守卫（deadline_guard）、job_runs 镜像、失败告警钩子。"""
from __future__ import annotations

import datetime as dt
import os
from dataclasses import dataclass

from fw import common as C

DEADLINE_DEFAULT = {"premarket": "10:00", "intraday_grace_min": 5, "close": "06:00+1", "weekly": "06:00+1",
                    "maintenance": "23:59", "premarket_watchdog": "09:20"}


@dataclass
class Guard:
    flow: str
    trade_date: str
    slot: str | None
    scheduled: dt.datetime
    late: bool
    skip: bool
    reason: str | None
    run_id: str


def _scheduled_time() -> tuple[dt.datetime, str]:
    try:
        from prefect.runtime import flow_run
        t, rid = flow_run.scheduled_start_time, flow_run.id
        if t is not None:
            t = dt.datetime.fromisoformat(str(t)) if not isinstance(t, dt.datetime) else t
            if t.tzinfo is None or t.utcoffset() is None:  # Prefect 可能给 naive/非标准时间对象：按 UTC 解释
                t = t.replace(tzinfo=dt.timezone.utc)
            # 重建为标准库 datetime，避免 pendulum/whenever 子类在比较时丢失时区
            return dt.datetime.fromtimestamp(t.timestamp(), C.TZ), str(rid or "")
    except Exception:  # noqa: BLE001
        pass
    return C.now(), ""


def _at(day: dt.date, hm: str) -> dt.datetime:
    plus = 0
    if "+" in hm:
        hm, p = hm.split("+", 1)
        plus = int(p)
    h, m = map(int, hm.split(":"))
    return dt.datetime.combine(day + dt.timedelta(days=plus), dt.time(h, m), tzinfo=C.TZ)


def is_trading_day(trade_date: str) -> tuple[bool, str]:
    d = dt.date.fromisoformat(trade_date)
    if d.weekday() >= 5:
        return False, "周末"
    hol = C.load_json(os.path.join(C.CONFIG_DIR, "holidays.json"), {}) or {}
    if trade_date in set(hol.get("closed") or []):
        return False, "节假日（config/holidays.json）"
    if trade_date == C.today_str():
        try:
            from fw.sources import quotes
            ms = quotes.market_status() or {}
            if ms.get("a_open_today") is False:
                return False, "market_status：今日 A 股休市"
        except Exception as e:  # noqa: BLE001
            return True, f"market_status 不可用（{e}），按工作日处理"
    return True, "交易日"


def deadline_guard(flow: str, trade_date: str | None = None, slot: str | None = None, force: bool = False) -> Guard:
    sched, rid = _scheduled_time()
    now = C.now()
    td = C.norm_date(trade_date) if trade_date else sched.strftime("%Y-%m-%d")
    sl = slot or (sched.strftime("%H:%M") if flow == "intraday" else None)
    cfg = {**DEADLINE_DEFAULT, **(C.system_config().get("deadlines") or {})}
    run_id = rid or f"local-{flow}-{now.strftime('%Y%m%d%H%M%S')}"
    if force:
        return Guard(flow, td, sl, sched, False, False, None, run_id)
    day = dt.date.fromisoformat(td)
    if flow == "intraday":
        plan = _at(day, sl)
        deadline = plan + dt.timedelta(minutes=int(cfg["intraday_grace_min"]))
        late = now > plan + dt.timedelta(minutes=2)
    else:
        deadline = _at(day, cfg.get(flow, "23:59"))
        late = now > sched + dt.timedelta(minutes=10)
    if now > deadline:
        return Guard(flow, td, sl, sched, late, True, f"已过截止时间 {deadline.strftime('%m-%d %H:%M')}（计划 {sched.strftime('%m-%d %H:%M')}）", run_id)
    if flow != "maintenance":
        ok, why = is_trading_day(td)
        if not ok:
            return Guard(flow, td, sl, sched, late, True, f"非交易日：{why}", run_id)
    if flow in ("premarket", "close", "weekly"):
        from fw.store import db, records
        with db.session() as conn:
            done = [r for r in records.runs_on(conn, td, flow) if r["status"] == "completed" and r["run_id"] != run_id]
        if done:
            return Guard(flow, td, sl, sched, late, True, f"今日 {flow} 已完成（{done[-1]['run_id']}），不重复执行", run_id)
    return Guard(flow, td, sl, sched, late, False, None, run_id)


def sched_log(msg: str):
    try:
        from fw.util import logroll
        C.append_text(str(logroll.path("sched.log")), f"{C.now().strftime('%H:%M:%S')} {msg}\n")
    except Exception:  # noqa: BLE001
        pass


def mirror_start(g: Guard):
    from fw.store import db, records
    with db.session() as conn:
        records.run_start(conn, g.run_id, g.flow, g.trade_date, g.scheduled.isoformat(timespec="seconds"), g.flow, g.late)


def mirror_end(g: Guard, status: str, summary=None, degraded=None):
    from fw.store import db, records
    with db.session() as conn:
        if status == "skipped":
            records.run_start(conn, g.run_id, g.flow, g.trade_date, g.scheduled.isoformat(timespec="seconds"), g.flow, g.late)
        records.run_end(conn, g.run_id, status, summary, degraded)
    sched_log(f"{g.flow} {g.trade_date} {g.slot or ''} {status}" + (f"：{summary}" if status == "skipped" else ""))


def on_flow_failure(flow, flow_run, state):
    """flow 失败 / 崩溃：job_runs 标记失败 + 系统告警（同一 flow run 只告警一次）。"""
    try:
        from fw.agent import output
        from fw.store import db, records
        msg = str(getattr(state, "message", "") or state)[:400]
        with db.session() as conn:
            conn.execute("UPDATE job_runs SET status='failed', ended_at=?, summary=? WHERE run_id=?",
                         (C.iso(), C.dumps({"error": msg}, None), str(flow_run.id)))
        output.alert(f"{flow.name} 失败", msg, None, dedup_key=f"flowfail-{flow_run.id}")
    except Exception:  # noqa: BLE001
        pass
