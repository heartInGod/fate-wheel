"""执行计划状态机（watchlist_selection_design.md 第 6 节）：分批建仓 / 做 T / 分批兑现。

台账 data/portfolio/holding_horizon.json（影子模式写 shadow_dir/holding_horizon.json）：逐只记录 sleeve、兑现周期、
预期收益、建仓批次、做 T 约束、兑现批次、plan_version。由系统写：
  - 周度选股入选 → create_from_selection()（planning）
  - 存量持仓没有计划 → bootstrap()（按当前两仓归属补建，预期收益不臆造：长线用估值目标价，短线留空）
  - 每次盘前 refresh()：按持仓与成交事实推导 status / 已建比例 / 批次状态，快照写 compute/execution_plan.json
  - 决策里 tranche + flags=plan_pause / plan_resume → apply_flags()（模型对批次的暂停 / 恢复判断）
状态是事实统计：planning（未建仓）→ building（已成交、未达目标 90%）→ holding → exiting（达到兑现阈值 / 临近到期）→ closed。
批次 trigger 是否满足、本步执行哪一批，由模型判断；系统只给状态与额度。
"""
from __future__ import annotations

import datetime as dt
import os

from fw import common as C

ENTRY_DEFAULT = {"trade": 3, "core": 3}
EXIT_DEFAULT = {"trade": [(1.0, 50), (1.6, 100)], "core": [(0.7, 33), (1.0, 50), (1.3, 100)]}   # × 预期收益
EXIT_PRICE_MULT = {"trade": [1.0, 1.6], "core": [0.9, 1.0, 1.15]}   # × 目标价：区间下沿卖 1/3、目标价卖 1/2、1.15 倍清仓
TRIGGERS = {
    "trade": ["回调到支撑且资金未转向", "放量突破前高或资金连续 2 日净流入", "回踩 MA20 不破且板块仍在前 5", "趋势确认后的最后一批"],
    "core": ["进入估值买入区或回调到支撑", "回调 5% 以上且驱动未变", "回踩 MA60 不破或业绩 / 订单兑现", "估值仍在买入区的最后一批"],
}
T_RULE = "两腿价差 ≥ 往返手续费 + 0.5%；单次不超过持仓 20%；当天买入的部分不能当天高抛"
NEAR_END_DAYS = 10


def ledger_path() -> str:
    if C.is_shadow():
        return os.path.join(C.abspath(C.system_config()["shadow_dir"]), "holding_horizon.json")
    return os.path.join(C.ROOT, "data", "portfolio", "holding_horizon.json")


def load() -> dict:
    doc = C.load_json(ledger_path(), None) or {}
    doc.setdefault("plans", {})
    return doc


def save(doc: dict, audit: list | None = None, by="system"):
    doc["updated_at"] = C.iso()
    from fw import schema as SC
    SC.validate({k: v for k, v in doc.items() if k in ("plans", "as_of", "updated_at")}, "fw/execution_plan")
    C.write_json_atomic(ledger_path(), doc)
    if audit:
        try:
            from fw.store import db
            with db.session() as conn:
                conn.executemany("INSERT INTO plan_audit(code, plan_version, op, detail, by, created_at) VALUES (?,?,?,?,?,?)",
                                 [(a["code"], a.get("plan_version"), a["op"], C.dumps(a.get("detail"), None), by, C.iso()) for a in audit])
        except Exception:  # noqa: BLE001
            pass


def _add_months(d: dt.date, n: int) -> dt.date:
    y, m = divmod(d.month - 1 + n, 12)
    y, m = d.year + y, m + 1
    days = [31, 29 if y % 4 == 0 and (y % 100 or y % 400 == 0) else 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31][m - 1]
    return dt.date(y, m, min(d.day, days))


def _exits(sleeve, n, expected, target_price=None):
    steps = EXIT_DEFAULT[sleeve]
    n = max(1, min(n or len(steps), len(steps)))
    steps = steps[:n - 1] + [(steps[n - 1][0], 100)] if n < len(steps) else steps
    out = []
    for i, (mult, pct) in enumerate(steps, 1):
        t = {"id": f"x{i}", "sell_pct": pct, "status": "pending"}
        if expected is not None:
            t["at_return_pct"] = round(expected * mult, 1)
        if target_price:
            t["at_price"] = round(target_price * EXIT_PRICE_MULT[sleeve][i - 1], 3)
        out.append(t)
    return out


def new_plan(code, name, sleeve, *, horizon_months, start_date, expected_return_pct=None, target_position_yuan=None,
             entry_tranches=None, first_zone=None, t_pair=True, exit_tranches=None, target_price=None, source="selection",
             notes=None) -> dict:
    n = max(1, min(int(entry_tranches or ENTRY_DEFAULT[sleeve]), 4))
    per = round(target_position_yuan / n) if target_position_yuan else None
    tr = [{"id": f"e{i}", "target_yuan": per, "zone": first_zone if i == 1 and first_zone else None,
           "trigger": TRIGGERS[sleeve][min(i - 1, 3)], "status": "pending"} for i in range(1, n + 1)]
    sd = dt.date.fromisoformat(C.norm_date(start_date))
    return {"code": code, "name": name, "sleeve": sleeve, "horizon_months": int(horizon_months),
            "start_date": sd.isoformat(), "horizon_end_date": _add_months(sd, int(horizon_months)).isoformat(),
            "expected_return_pct": expected_return_pct, "target_position_yuan": target_position_yuan, "source": source,
            "status": "planning", "entry": {"average_cost": None, "filled_yuan": 0, "filled_pct": 0, "tranches": tr},
            "t_pair": {"enabled": bool(t_pair), "rule": T_RULE, "max_frac": 0.2, "last_done": None},
            "exit": {"trigger": ("收益达标分批卖出；跌破 MA20 / 资金转向 / 板块转冷 / 到期未达标复盘退出" if sleeve == "trade"
                                 else "达到 6–12 个月目标区间分批卖出；基本面恶化（业绩变脸、前提失效）提前退出"),
                     "tranches": _exits(sleeve, exit_tranches, expected_return_pct, target_price)},
            "plan_version": 1, "last_review": sd.isoformat(), "notes": list(notes or [])}


def create_from_selection(doc: dict, v: dict, select_date: str, target_cap_yuan: float | None) -> tuple[dict, dict]:
    """入选 → planning 计划。已有未关闭计划的：更新 sleeve / 周期 / 预期 / 首批区间并升版本（已成交的批次保留）。"""
    code = v["code"]
    seed = v.get("plan_seed") or {}
    sleeve = v.get("sleeve") or "trade"
    hm = v.get("horizon_months") or (3 if sleeve == "trade" else 12)
    tgt = seed.get("target_position_yuan")
    if target_cap_yuan and (not tgt or tgt > target_cap_yuan):
        tgt = round(target_cap_yuan)
    old = doc["plans"].get(code)
    plan = new_plan(code, v.get("name"), sleeve, horizon_months=hm, start_date=select_date,
                    expected_return_pct=v.get("expected_return_pct"), target_position_yuan=tgt,
                    entry_tranches=seed.get("entry_tranches"), first_zone=v.get("entry_zone"),
                    t_pair=seed.get("t_pair_enabled", True), exit_tranches=seed.get("exit_tranches"),
                    source=f"weekly-select-{C.compact_date(select_date)}")
    op = "create"
    if old and old.get("status") != "closed":
        done = [t for t in old["entry"]["tranches"] if t["status"] in ("filled", "partial")]
        if done:
            plan["entry"]["tranches"] = done + [dict(t, id=f"e{len(done) + i}") for i, t in enumerate(plan["entry"]["tranches"][len(done):], 1)]
        plan["start_date"] = old.get("start_date") or plan["start_date"]
        plan["plan_version"] = int(old.get("plan_version") or 1) + 1
        op = "reselect"
    doc["plans"][code] = plan
    return plan, {"code": code, "plan_version": plan["plan_version"], "op": op,
                  "detail": {"sleeve": sleeve, "horizon_months": hm, "expected": v.get("expected_return_pct"), "target_yuan": tgt}}


def bootstrap(doc: dict, positions: list[dict], limits: dict, core: dict, trade_date: str) -> list[dict]:
    """存量持仓没有计划：按当前两仓归属补建（已建满 → holding）。预期收益不臆造：长线用目标价空间，短线留空。"""
    audit = []
    for p in positions:
        code = str(p.get("code"))
        if code in doc["plans"] and doc["plans"][code].get("status") != "closed":
            continue
        sleeve = (limits.get(code) or {}).get("sleeve")
        sleeve = "core" if sleeve == "core" else "trade"
        c = core.get(code) or {}
        price, shares, cost = C.to_float(p.get("price")), C.to_float(p.get("shares")) or 0, C.to_float(p.get("cost"))
        value = (price or cost or 0) * shares
        target_price = C.to_float(c.get("target")) if sleeve == "core" else None
        exp = round((target_price / cost - 1) * 100, 1) if target_price and cost else None
        plan = new_plan(code, p.get("position_name") or p.get("name"), sleeve, horizon_months=12 if sleeve == "core" else 3,
                        start_date=trade_date, expected_return_pct=exp, target_position_yuan=round(value) if value else None,
                        entry_tranches=1, t_pair=True, target_price=target_price, source="bootstrap",
                        notes=["存量持仓补建：目标仓位按当前市值，" + ("兑现按估值目标价" if target_price else "预期收益未设定，按 3 个月窗口与信号判断兑现")])
        plan["entry"]["tranches"][0].update(status="filled", date=p.get("base_date") or trade_date, trigger="存量持仓")
        doc["plans"][code] = plan
        audit.append({"code": code, "plan_version": 1, "op": "bootstrap", "detail": {"sleeve": sleeve, "expected": exp}})
    return audit


def _ops(code, since):
    try:
        from fw.store import db
        with db.session() as conn:
            return db.rows(conn, "SELECT trade_date, side, qty, price FROM operations WHERE code=? AND trade_date>=? ORDER BY trade_date, id",
                           (code, since))
    except Exception:  # noqa: BLE001
        return []


def evaluate(plan: dict, pos: dict | None, price: float | None, trade_date: str) -> dict:
    """由持仓与成交事实推导计划状态（不做决策）。返回带进度字段的计划副本。"""
    p = {**plan, "entry": {**plan["entry"], "tranches": [dict(t) for t in plan["entry"]["tranches"]]},
         "exit": {**plan["exit"], "tranches": [dict(t) for t in plan["exit"]["tranches"]]}}
    if p["status"] == "closed":
        return p
    shares = C.to_float((pos or {}).get("shares")) or 0
    cost = C.to_float((pos or {}).get("cost"))
    ops = _ops(plan["code"], plan.get("start_date") or trade_date)
    bought = sum(o["qty"] for o in ops if o["side"] == "buy")
    sold = sum(o["qty"] for o in ops if o["side"] == "sell")
    filled = round(shares * (cost or price or 0)) if shares else 0
    tgt = C.to_float(p.get("target_position_yuan"))
    p["entry"]["filled_yuan"] = filled
    p["entry"]["average_cost"] = cost if shares else None
    p["entry"]["filled_pct"] = round(filled / tgt * 100, 1) if tgt else (100.0 if shares else 0.0)
    if p["source"] != "bootstrap":   # 新计划：按已建金额依次标记建仓批次
        left = filled
        for t in p["entry"]["tranches"]:
            need = C.to_float(t.get("target_yuan")) or 0
            if left >= need * 0.9 and need:
                t["status"], left = "filled", left - need
            elif left > 0 and left >= need * 0.1:
                t["status"], left = "partial", 0
            elif t["status"] in ("filled", "partial"):
                t["status"] = "pending"
    ret = round((price / cost - 1) * 100, 2) if price and cost and shares else None
    p["return_pct"] = ret
    peak = max(shares + sold, bought) or 0
    sold_frac = sold / peak * 100 if peak else 0
    acc = 0.0
    for t in p["exit"]["tranches"]:
        acc = t["sell_pct"] if t["sell_pct"] >= 100 else acc + (100 - acc) * t["sell_pct"] / 100
        t["reached"] = bool((ret is not None and t.get("at_return_pct") is not None and ret >= t["at_return_pct"])
                            or (price and t.get("at_price") and price >= t["at_price"]))
        if sold_frac >= acc - 1:
            t["status"] = "filled"
    end = dt.date.fromisoformat(p["horizon_end_date"])
    days_left = (end - dt.date.fromisoformat(trade_date)).days
    p["days_left"] = days_left
    reached = [t for t in p["exit"]["tranches"] if t.get("reached") and t["status"] == "pending"]
    p["overdue_exit"] = bool(reached and any(t.get("first_reached") and (dt.date.fromisoformat(trade_date) - dt.date.fromisoformat(t["first_reached"])).days >= 3
                                             for t in reached))
    if shares <= 0:
        p["status"] = "closed" if sold > 0 and bought > 0 else "planning"
        if p["status"] == "closed":
            p["closed_reason"] = "已全部卖出"
    elif reached or days_left <= NEAR_END_DAYS or any(t["status"] == "filled" for t in p["exit"]["tranches"]):
        p["status"] = "exiting"
    elif p["entry"]["filled_pct"] >= 90:
        p["status"] = "holding"
    else:
        p["status"] = "building"
    return p


def refresh(trade_date, positions: list[dict], watch_codes: set, limits: dict, core: dict, job_run_id=None) -> dict:
    """盘前：补建存量计划 → 逐只推导状态 → 写回台账（状态 / 批次）→ 快照 compute/execution_plan.json。"""
    from fw.daily import DailyPack
    doc = load()
    audit = bootstrap(doc, positions, limits, core, trade_date)
    pos = {str(p.get("code")): p for p in positions}
    snap = {}
    for code, plan in list(doc["plans"].items()):
        if plan.get("status") == "closed":
            continue
        if code not in pos and code not in watch_codes and plan.get("status") == "planning":
            plan.update(status="closed", closed_reason="未建仓且已不在观察池")
            audit.append({"code": code, "plan_version": plan.get("plan_version"), "op": "close", "detail": plan["closed_reason"]})
            continue
        price = C.to_float((pos.get(code) or {}).get("price")) or C.to_float((limits.get(code) or {}).get("price"))
        ev = evaluate(plan, pos.get(code), price, trade_date)
        for t in plan["exit"]["tranches"]:   # 记录首次达到兑现阈值的日期（判断兑现拖延）
            e = next((x for x in ev["exit"]["tranches"] if x["id"] == t["id"]), {})
            if e.get("reached") and not t.get("first_reached"):
                t["first_reached"] = trade_date
        if ev["status"] != plan["status"]:
            audit.append({"code": code, "plan_version": plan.get("plan_version"), "op": "status",
                          "detail": f"{plan['status']} → {ev['status']}"})
        plan["status"] = ev["status"]
        plan["entry"]["tranches"] = [{k: v for k, v in t.items()} for t in ev["entry"]["tranches"]]
        for t, e in zip(plan["exit"]["tranches"], ev["exit"]["tranches"]):
            t["status"] = e["status"]
        plan["entry"].update({k: ev["entry"][k] for k in ("average_cost", "filled_yuan", "filled_pct")})
        if ev.get("closed_reason"):
            plan["closed_reason"] = ev["closed_reason"]
        plan["last_review"] = trade_date
        snap[code] = ev
    doc["as_of"] = trade_date
    save(doc, audit)
    out = {"as_of": trade_date, "plans": snap}
    DailyPack(trade_date, job_run_id).write_json("compute/execution_plan.json", "execution_plan", C.jsonable(out),
                                                 name="execution_plan", critical=False)
    return {"plans": len(snap), "changes": len(audit)}


def snapshot(trade_date) -> dict:
    from fw.daily import DailyPack
    return DailyPack(trade_date).read("compute/execution_plan.json") or {}


def apply_flags(actions: list[dict], decision_id: str) -> list[str]:
    """模型对批次的暂停 / 恢复（flags=plan_pause / plan_resume + tranche）。影子模式不写。"""
    if C.is_shadow():
        return []
    doc = load()
    audit, out = [], []
    for a in actions:
        if a.get("validation") == "rejected" or not a.get("tranche"):
            continue
        plan = doc["plans"].get(str(a["code"]))
        if not plan:
            continue
        fl = set(a.get("flags") or []) | set(a.get("plan_flags") or [])
        new = "paused" if "plan_pause" in fl else "pending" if "plan_resume" in fl else None
        if not new:
            continue
        for t in plan["entry"]["tranches"] + plan["exit"]["tranches"]:
            if t["id"] == a["tranche"] and t["status"] in ("pending", "paused") and t["status"] != new:
                t["status"] = new
                plan["plan_version"] = int(plan.get("plan_version") or 1) + 1
                audit.append({"code": plan["code"], "plan_version": plan["plan_version"], "op": f"tranche_{new}",
                              "detail": {"tranche": t["id"], "decision": decision_id, "reason": (a.get("reason") or "")[:200]}})
                out.append(f"{plan['code']} {t['id']} → {new}")
    if audit:
        save(doc, audit, by=f"fw:{decision_id}")
    return out


def sleeve_of(code, plans: dict, fallback=None):
    p = plans.get(code)
    return p["sleeve"] if p and p.get("status") != "closed" else fallback


def render(code, plan) -> tuple[list[str], set]:
    """计划状态区块（事实，永远完整进入上下文）。"""
    keys = {f"plan.{code}"}
    st = {"planning": "已入选未建仓", "building": "建仓中", "holding": "已建满", "exiting": "兑现中", "closed": "已结束"}.get(plan["status"], plan["status"])
    e = plan["entry"]
    L = [f"- [plan.{code}] 执行计划｜{'长线' if plan['sleeve'] == 'core' else '短线'} {plan['horizon_months']} 个月（{plan.get('start_date')} → {plan.get('horizon_end_date')}，"
         f"剩 {plan.get('days_left', '-')} 天）｜状态 **{st}**｜预期收益 {plan.get('expected_return_pct') if plan.get('expected_return_pct') is not None else '未设定'}%"
         f"｜目标仓位 {plan.get('target_position_yuan') or '-'} 元，已建 {e.get('filled_yuan') or 0} 元（{e.get('filled_pct') or 0}%）"
         + (f"｜成本 {e['average_cost']}" if e.get("average_cost") else "") + (f"｜浮盈 {plan['return_pct']}%" if plan.get("return_pct") is not None else "")]
    for t in e["tranches"]:
        keys.add(f"plan.{code}.{t['id']}")
        L.append(f"  - [plan.{code}.{t['id']}] 建仓 {t['id']}：{t.get('target_yuan') or '-'} 元，区间 {t.get('zone') or '-'}，条件「{t.get('trigger') or '-'}」，{t['status']}")
    tp = plan.get("t_pair") or {}
    if tp.get("enabled"):
        keys.add(f"plan.{code}.t")
        L.append(f"  - [plan.{code}.t] 做T：{tp.get('rule')}（上次 {tp.get('last_done') or '-'}）")
    for t in plan["exit"]["tranches"]:
        keys.add(f"plan.{code}.{t['id']}")
        cond = "、".join(x for x in (f"收益 ≥ {t['at_return_pct']}%" if t.get("at_return_pct") is not None else "",
                                     f"价格 ≥ {t['at_price']}" if t.get("at_price") else "") if x) or "按信号判断"
        L.append(f"  - [plan.{code}.{t['id']}] 兑现 {t['id']}：{cond} 卖 {t['sell_pct']}%，{t['status']}" + ("，**已达到阈值**" if t.get("reached") and t["status"] == "pending" else ""))
    L.append(f"  - 退出条件：{plan['exit'].get('trigger')}")
    if plan.get("overdue_exit"):
        L.append("  - ⚠ 兑现阈值已达到 3 天以上仍未卖出：若继续持有须在 reason 说明，并在 flags 标 overdue_exit")
    return L, keys
