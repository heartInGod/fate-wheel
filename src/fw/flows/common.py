"""flow 公共部分：交易日 / 时点解析、规则驱动的守卫（deadline_guard，规则在 config/guards.json）、job_runs 镜像、失败告警钩子。"""
from __future__ import annotations

import datetime as dt
import os
from dataclasses import dataclass, field

from fw import common as C

GUARDS_PATH = os.path.join(C.CONFIG_DIR, "guards.json")
CHECK_ORDER = ("calendar", "trade_date", "window", "dedup", "precondition")
ALLOWED = {"calendar": {"trading_day", "last_trading_day_of_week", "saturday", "any_day"},
           "trade_date": {"run_day", "prev_trading_day"},
           "dedup": {"per_day", "per_slot", "per_week", "none"}}


class GuardConfigError(ValueError):
    pass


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
    checks: dict = field(default_factory=dict)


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


def _holidays() -> set:
    hol = C.load_json(os.path.join(C.CONFIG_DIR, "holidays.json"), {}) or {}
    return set(hol.get("closed") or [])


def is_trading_day(trade_date: str) -> tuple[bool, str]:
    d = dt.date.fromisoformat(trade_date)
    if d.weekday() >= 5:
        return False, "周末"
    if trade_date in _holidays():
        return False, "节假日（config/holidays.json）"
    # 指数行情要到集合竞价后才出现当天日期；开盘前只能信节假日表，否则盘前必被误判为休市
    if trade_date == C.today_str() and C.now().time() >= dt.time(9, 30):
        try:
            from fw.sources import quotes
            ms = quotes.market_status() or {}
            if ms.get("a_open_today") is False:
                return False, "market_status：今日 A 股休市"
        except Exception as e:  # noqa: BLE001
            return True, f"market_status 不可用（{e}），按工作日处理"
    return True, "交易日"


def prev_trading_day(day: dt.date) -> dt.date:
    hol = _holidays()
    d = day - dt.timedelta(days=1)
    while d.weekday() >= 5 or d.isoformat() in hol:
        d -= dt.timedelta(days=1)
    return d


def is_last_trading_day_of_week(trade_date) -> bool:
    d = dt.date.fromisoformat(C.norm_date(trade_date))
    if d.weekday() == 4:
        return True
    hol = _holidays()
    nxt = d + dt.timedelta(days=1)
    while nxt.weekday() < 5 and nxt.isoformat() in hol:
        nxt += dt.timedelta(days=1)
    return nxt.weekday() >= 5


# ---------------------------------------------------------------- 规则

def load_rules(path: str | None = None) -> dict:
    doc = C.load_json(path or GUARDS_PATH)
    if not isinstance(doc, dict) or "_default" not in doc:
        raise GuardConfigError(f"守卫规则不可用：{path or GUARDS_PATH}")
    for name, r in doc.items():
        if name.startswith("_") and name != "_default" or not isinstance(r, dict):
            continue
        for k in CHECK_ORDER:
            if k not in r:
                raise GuardConfigError(f"guards.json {name} 缺少 {k}")
        for k, ok in ALLOWED.items():
            if r[k] not in ok:
                raise GuardConfigError(f"guards.json {name}.{k}={r[k]!r} 不在 {sorted(ok)}")
        if not isinstance(r["window"], dict) or not r["window"].get("deadline"):
            raise GuardConfigError(f"guards.json {name}.window 缺少 deadline")
        bad = [x for x in r.get("force") or [] if x not in CHECK_ORDER]
        if bad:
            raise GuardConfigError(f"guards.json {name}.force 有未知校验项 {bad}")
    return doc


def rules_for(flow: str, path: str | None = None) -> dict:
    doc = load_rules(path)
    return doc.get(flow) or doc["_default"]


def _done_runs(flow, trade_dates, run_id):
    from fw.store import db, records
    out = []
    with db.session() as conn:
        for d in trade_dates:
            out += [r for r in records.runs_on(conn, d, flow) if r["status"] == "completed" and r["run_id"] != run_id]
    return out


def _check_calendar(rule, g, run_day):
    if rule == "any_day":
        return True, "不限日历"
    if rule == "saturday":
        return (run_day.weekday() == 5, "运行日是周六" if run_day.weekday() == 5 else f"运行日 {run_day} 不是周六")
    ok, why = is_trading_day(g.trade_date)
    if not ok:
        return False, f"非交易日：{why}"
    if rule == "last_trading_day_of_week" and not is_last_trading_day_of_week(g.trade_date):
        return False, "不是本周最后一个交易日"
    return True, why


def _check_window(rule, g, run_day, now):
    dl = rule["deadline"]
    if dl.startswith("slot"):
        plan = _at(dt.date.fromisoformat(g.trade_date), g.slot or "00:00")
        deadline = plan + dt.timedelta(minutes=int(dl.split("+")[1].rstrip("m")))
        la = rule.get("late_after") or "slot+2m"
        g.late = now > plan + dt.timedelta(minutes=int(la.split("+")[1].rstrip("m")))
    else:
        base = run_day if rule.get("base") == "run_day" else dt.date.fromisoformat(g.trade_date)
        deadline = _at(base, dl)
        g.late = now > g.scheduled + dt.timedelta(minutes=int(rule.get("late_after_min", 10)))
    if now > deadline:
        return False, f"已过截止时间 {deadline.strftime('%m-%d %H:%M')}（计划 {g.scheduled.strftime('%m-%d %H:%M')}）"
    return True, f"截止 {deadline.strftime('%m-%d %H:%M')}{'，延迟' if g.late else ''}"


def _check_dedup(rule, g):
    if rule in ("none", "per_slot"):   # 同一时点由 Prefect 部署并发限制（CANCEL_NEW）保证不重复
        return True, "不去重" if rule == "none" else "按时点（部署并发限制）"
    d = dt.date.fromisoformat(g.trade_date)
    days = [g.trade_date] if rule == "per_day" else [(d - dt.timedelta(days=d.weekday()) + dt.timedelta(days=i)).isoformat() for i in range(7)]
    done = _done_runs(g.flow, days, g.run_id)
    if done:
        return False, f"{'今日' if rule == 'per_day' else '本周'} {g.flow} 已完成（{done[-1]['run_id']}），不重复执行"
    return True, "未完成过"


def _pre_ledger_ready(g):
    from fw.store import ledger
    return (bool(ledger.holdings_rows(derive=False)), "台账有持仓" if ledger.holdings_rows(derive=False) else "台账没有持仓")


def _pre_no_premarket_today(g):
    from fw.store import db, records
    with db.session() as conn:
        live = [r for r in records.runs_on(conn, g.trade_date, "premarket") if r["status"] in ("running", "completed")]
    return (not live, "今天还没有盘前运行记录" if not live else f"premarket 已有运行记录（{live[-1]['status']}）")


def _pre_premarket_pack_ready(g):
    from fw.daily import DailyPack
    m = DailyPack(g.trade_date).manifest()
    return (bool(m.get("ready")), "盘前数据包就绪" if m.get("ready") else "盘前数据包未就绪（盘中按降级运行）")


def _pre_plans_ready(g):
    from fw.daily import DailyPack
    ok = DailyPack(g.trade_date).exists("compute/execution_plan.json")
    return ok, "执行计划快照就绪" if ok else "今天没有执行计划快照"


def _pre_prev_day_closed(g):
    close = _at(dt.date.fromisoformat(g.trade_date), "15:30")
    return (C.now() >= close, f"{g.trade_date} 已收盘" if C.now() >= close else f"{g.trade_date} 还没收盘")


def _pre_prev_pack_ready(g):
    from fw.daily import DailyPack
    m = DailyPack(g.trade_date).manifest()
    return (bool(m.get("ready")), "上一交易日数据包就绪" if m.get("ready") else "上一交易日数据包未就绪（大盘信号可能缺失）")


PRECONDITIONS = {"ledger_ready": _pre_ledger_ready, "no_premarket_today": _pre_no_premarket_today,
                 "premarket_pack_ready": _pre_premarket_pack_ready, "plans_ready": _pre_plans_ready,
                 "prev_day_closed": _pre_prev_day_closed, "prev_pack_ready": _pre_prev_pack_ready}


def _check_precondition(rule, g):
    notes = []
    for name in rule or []:
        soft = name.startswith("?")
        fn = PRECONDITIONS.get(name.lstrip("?"))
        if not fn:
            return False, f"未知前置条件 {name}"
        try:
            ok, why = fn(g)
        except Exception as e:  # noqa: BLE001
            ok, why = False, f"{name} 检查失败：{e}"
        if not ok and not soft:
            return False, why
        notes.append(why)
    return True, "；".join(notes) or "无前置条件"


def deadline_guard(flow: str, trade_date: str | None = None, slot: str | None = None, force: bool = False,
                   rules_path: str | None = None) -> Guard:
    rule = rules_for(flow, rules_path)
    sched, rid = _scheduled_time()
    now = C.now()
    run_day = sched.date()
    run_id = rid or f"local-{flow}-{now.strftime('%Y%m%d%H%M%S')}"
    sl = slot or (sched.strftime("%H:%M") if flow == "intraday" else None)
    td = C.norm_date(trade_date) if trade_date else (
        run_day.isoformat() if rule["trade_date"] == "run_day" else prev_trading_day(run_day).isoformat())
    g = Guard(flow, td, sl, sched, False, False, None, run_id)
    bypass = set(rule.get("force") or []) if force else set()
    for name in CHECK_ORDER:
        if name == "trade_date":
            g.checks[name] = {"ok": True, "why": f"{rule['trade_date']} → {td}" + ("（参数指定）" if trade_date else "")}
            continue
        if name in bypass:
            g.checks[name] = {"ok": True, "why": "force 放行"}
            continue
        ok, why = {"calendar": lambda: _check_calendar(rule["calendar"], g, run_day),
                   "window": lambda: _check_window(rule["window"], g, run_day, now),
                   "dedup": lambda: _check_dedup(rule["dedup"], g),
                   "precondition": lambda: _check_precondition(rule.get("precondition"), g)}[name]()
        g.checks[name] = {"ok": ok, "why": why}
        if not ok:
            g.skip, g.reason = True, f"{name}: {why}"
            return g
    return g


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
    if isinstance(summary, dict):
        summary = {**summary, "guard": g.checks}
    elif status == "skipped":
        summary = {"reason": summary, "guard": g.checks}
    with db.session() as conn:
        if status == "skipped":
            records.run_start(conn, g.run_id, g.flow, g.trade_date, g.scheduled.isoformat(timespec="seconds"), g.flow, g.late)
        records.run_end(conn, g.run_id, status, summary, degraded)
    sched_log(f"{g.flow} {g.trade_date} {g.slot or ''} {status}" + (f"：{g.reason}" if status == "skipped" else ""))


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
