"""L2 计算：只输出事实、状态、上限、证据，不输出「买/卖多少」的动作。

复用旧引擎（signals_engine / core_value / portfolio_risk / market_regime / auto_params），
把它们的输出改写成：
  regime.json       市场宽度分档、国家队脉搏分级、动态阈值档位
  levels.json       价位、阈值、可卖数量、买入空间
  core_state.json   长线状态：分区/目标价/成本约束 → flags；limits（硬上限）；advisory（只提示）；
                    system_lean（旧规则的倾向，供模型对照、评估 vs_system，不是指令）
  risk_state.json   组合风险（一期只提示，不进 max_buy_qty）
  limits.json       逐标的硬约束汇总（校验器只读这一个文件）
  thesis_state.json 前提时效
  eval_summary.json 上一交易日评估摘要
  triggers_<slot>.json  盘中规则触发的观察（带证据、EV，不带动作）
"""
from __future__ import annotations

import datetime as dt
import glob
import os

from fw import common as C
from fw.collectors import assemble_snapshot, intraday_snapshot
from fw.daily import DailyPack


class DataNotReady(RuntimeError):
    def __init__(self, missing):
        self.missing = missing
        super().__init__("关键数据缺失：" + "、".join(missing))


def _f(v):
    return C.to_float(v)


def _lot(code):
    return 200 if str(code).startswith("688") else 100


def _round_lot(q, lot):
    return max(0, int((q or 0) // lot * lot))


def _engines():
    from fw.engine import auto_params as ap
    from fw.engine import core_value as cv
    from fw.engine import signals_engine as se
    from fw.engine import signal_store as st
    from fw.engine import market_regime as mr
    return ap, cv, se, st, mr


# ---------------------------------------------------------------- 长线状态

def _lean(text, qty):
    t = text or ""
    if qty and ("买" in t or "新建" in t):
        return "buy"
    if qty and any(w in t for w in ("卖", "清仓", "减仓", "退出")):
        return "sell"
    return "none"


def core_items(core_status: dict, snap: dict, params: dict) -> list[dict]:
    """cv.status() 的 items → 无动作的状态 + 证据 + 上限。"""
    ap, cv, se, st, mr = _engines()
    pos = {str(p.get("code")): p for p in snap.get("positions") or []}
    acc = snap.get("account") or {}
    TA, cash = _f(acc.get("total_assets")), _f(acc.get("cash_available"))
    sc = cv.sleeve_cfg(params)
    cc = sc.get("core") or {}
    sz = (params.get("auto") or {}).get("sizing") or {}
    tw, cap = cc.get("target_weight", 0.10), sz.get("position_cap", 0.2)
    summ = core_status.get("summary") or {}
    core_room = _f(summ.get("core_room_left"))
    budget = _f(summ.get("core_budget"))
    core_val = _f(summ.get("core_value")) or 0
    room_total = (budget - core_val) if budget is not None else None
    cash_left = max(0.0, (cash or 0) - sz.get("cash_floor", 0) * (TA or 0))
    maxp = sz.get("max_positions", 8)
    n_core = summ.get("n_core") or 0
    pr = core_status.get("portfolio_risk") or {}
    over_budget = bool(pr.get("known_loss_frac") is not None and (pr.get("limits") or {}).get("portfolio_loss_frac")
                       and pr["known_loss_frac"] > pr["limits"]["portfolio_loss_frac"])
    out = []
    for r in core_status.get("items") or []:
        code = str(r.get("code"))
        p = pos.get(code) or {}
        price = _f(r.get("price"))
        lot = _lot(code)
        value = _f(r.get("value")) or 0
        risk = r.get("risk") or {}
        flags = [{"id": f"zone_{r.get('zone')}", "detail": f"分区 {r.get('zone_name') or r.get('zone')}"
                  + (f"，目标价 {r.get('target')}，空间 {r.get('upside_pct')}%" if r.get("target") else "")}]
        if r.get("changed"):
            flags.append({"id": "zone_changed", "detail": f"分区由复查时的 {r.get('zone_at_review')} 变为 {r.get('zone')}"})
        if r.get("cost_block"):
            flags.append({"id": "cost_gate_block", "detail": r["cost_block"]})
        elif r.get("zone") == "buy" and r.get("held") and _f(r.get("cost")) and price:
            lim = _f(r["cost"]) * (1 - (cv.DEFAULTS.get("add_below_cost_pct", 8)) / 100)
            if price <= lim:
                flags.append({"id": "cost_dilution_ok", "detail": f"现价 {price} ≤ 成本×{1 - cv.DEFAULTS['add_below_cost_pct'] / 100:.2f}={lim:.2f}"})
        if r.get("entry_block"):
            flags.append({"id": "entry_block", "detail": r["entry_block"]})
        if r.get("review"):
            flags.append({"id": "logic_review", "detail": "；".join(map(str, r["review"]))})
        if r.get("data_block"):
            flags.append({"id": "data_block", "detail": r["data_block"]})
        if risk.get("state") and risk.get("state") != "normal":
            flags.append({"id": f"risk_{risk['state']}", "detail": "；".join(risk.get("reasons") or []) or risk["state"]})
        tech = p.get("tech") or {}
        if price and _f(tech.get("ma20")) and price < _f(tech["ma20"]):
            flags.append({"id": "below_ma20", "detail": f"现价 {price} 低于 MA20 {tech['ma20']}"})
        ff = [x for x in (p.get("fund_flow_5d") or []) if isinstance(x, dict)]
        neg = 0
        for x in sorted(ff, key=lambda x: x.get("date") or "", reverse=True):
            if (_f(x.get("main_net")) or 0) < 0:
                neg += 1
            else:
                break
        if neg >= 3:
            flags.append({"id": "main_outflow_streak", "detail": f"主力资金连续 {neg} 日净流出"})
        if over_budget:
            flags.append({"id": "portfolio_risk_over_budget",
                          "detail": f"组合已知情景损失 {pr['known_loss_frac'] * 100:.1f}% > 预算 {pr['limits']['portfolio_loss_frac'] * 100:.0f}%"})

        # ---- 硬上限（可执行性）
        max_buy, why = 0, None
        if r.get("data_block"):
            why = "数据不可用：" + r["data_block"]
        elif not price:
            why = "无现价"
        elif risk.get("state") in ("reduce", "exit") or risk.get("block_add"):
            why = "风险契约暂停加仓：" + ("；".join(risk.get("reasons") or []) or risk.get("state", ""))
        elif r.get("sleeve") == "candidate" and n_core >= maxp:
            why = f"长线仓已满 {maxp} 只"
        else:
            if r.get("sleeve") == "candidate":
                aim = tw * TA / 2 if TA else 0
                gap = aim
            else:
                aim = min(tw, cap) * TA if TA else 0
                gap = aim - value
            room = room_total if room_total is not None else (core_room or 0)
            amt = min(gap, room, cash_left)
            max_buy = _round_lot(amt / price, lot) if amt > 0 else 0
            parts = {"离目标仓位差额": gap, "长线仓预算余额": room, "可用现金（扣现金底线）": cash_left}
            why = min(parts, key=lambda k: parts[k]) + "（整手）"
        max_sell = int(max(0, min(_f(r.get("available")) or 0, _f(r.get("shares")) or 0)))

        rbc = r.get("risk_budget_check") or {}
        if rbc:
            capacity = rbc.get("shadow_qty")
        elif max_buy and pr:
            from fw.engine import portfolio_risk as PR
            capq = PR.buy_capacity(code, pr, price)
            capacity = _round_lot((capq.get("amount") or 0) / price, lot) if price else 0
        else:
            capacity = None
        advisory = {"portfolio_risk": {"over_budget": over_budget,
                                       "loss_pct": round(pr["known_loss_frac"] * 100, 1) if pr.get("known_loss_frac") is not None else None,
                                       "budget_pct": round((pr.get("limits") or {}).get("portfolio_loss_frac", 0) * 100, 1) if pr.get("limits") else None,
                                       "capacity_qty": capacity,
                                       "note": rbc.get("reason") or "组合风险预算一期只提示，不裁剪数量"}}
        lean_text, lean_qty = r.get("review_action") or r.get("action") or "", r.get("review_qty") or r.get("qty") or 0
        out.append({
            "code": code, "name": r.get("name"), "sleeve": r.get("sleeve"), "held": bool(r.get("held")),
            "kind": r.get("kind"), "zone": r.get("zone") or "na", "zone_name": r.get("zone_name"),
            "target": _f(r.get("target")), "upside_pct": _f(r.get("upside_pct")), "price": price,
            "cost": _f(r.get("cost")), "breakeven": _f(r.get("breakeven")), "pnl_pct": _f(r.get("pnl_pct")),
            "weight_pct": round(value / TA * 100, 1) if TA else None,
            "target_weight_pct": round(min(tw, cap) * 100, 1),
            "gap_to_target_yuan": round(min(tw, cap) * TA - value) if TA else None,
            "premium_pct": _f(r.get("premium_pct")), "industry": r.get("industry"),
            "flags": flags,
            "limits": {"max_buy_qty": max_buy, "max_buy_reason": why, "max_sell_qty": max_sell},
            "advisory": advisory,
            "system_lean": {"direction": _lean(lean_text, lean_qty), "size": lean_qty or 0, "text": lean_text},
            "scenarios": r.get("scenarios"),
        })
    return out


# ---------------------------------------------------------------- 逐标的硬约束汇总

def build_limits(snap, levels, core_list, params) -> dict:
    """校验器唯一读取的上限表：按代码给出 价格、涨跌停、手数、可卖、可买上限、两仓归属、提示。"""
    ap, cv, se, st, mr = _engines()
    acc = snap.get("account") or {}
    TA = _f(acc.get("total_assets"))
    lv = {str(x["code"]): x for x in levels.get("levels") or []}
    core_map = {c["code"]: c for c in core_list}
    pf = levels.get("portfolio") or {}
    sz = (params.get("auto") or {}).get("sizing") or {}
    out = {}
    for p in snap.get("positions") or []:
        code = str(p.get("code"))
        price = _f(p.get("price"))
        L = lv.get(code) or {}
        sleeve = L.get("sleeve") or "trade"
        c = core_map.get(code)
        avail = int(max(0, _f(p.get("available")) or 0))
        if c and sleeve == "core":
            mb, why = c["limits"]["max_buy_qty"], c["limits"]["max_buy_reason"]
            adv = c["advisory"]
        else:
            room = _f(L.get("buy_room_yuan"))
            mb = _round_lot(room / price, _lot(code)) if room and price else 0
            why = "交易仓：单只上限/现金底线/交易仓预算三者取小" if room is not None else "交易仓买入空间不可用（动态阈值未生效）"
            if (pf.get("trade_room") or 0) < 0:
                mb, why = 0, f"交易仓超预算 {-pf['trade_room']:.0f} 元：只卖不买（做T 不受影响）"
            adv = {}
        out[code] = {"code": code, "name": p.get("position_name") or p.get("name"), "held": True, "sleeve": sleeve,
                     "price": price, "prev_close": _f(p.get("prev_close")),
                     "limit_up": _f(p.get("limit_up")), "limit_down": _f(p.get("limit_down")),
                     "lot": _lot(code), "t0": bool(p.get("locked_today") == 0 and "T+0" in str(p.get("type") or "")),
                     "shares": _f(p.get("shares")), "max_sell_qty": avail,
                     "max_buy_qty": mb, "max_buy_reason": why, "advisory": adv}
    for w in levels.get("watch_levels") or []:
        code = str(w["code"])
        if code in out:
            continue
        price = _f(w.get("price"))
        cash = _f(acc.get("cash_available")) or 0
        room_cash = cash - sz.get("cash_floor", 0.2) * (TA or 0)
        room_pos = sz.get("position_cap", 0.2) * TA if TA else 0
        trade_room = pf.get("trade_room")
        room = min(x for x in (room_cash, room_pos, trade_room if trade_room is not None else room_cash))
        out[code] = {"code": code, "name": w.get("name"), "held": False, "sleeve": "trade", "price": price,
                     "prev_close": None, "limit_up": None, "limit_down": None, "lot": _lot(code), "shares": 0,
                     "max_sell_qty": 0, "max_buy_qty": _round_lot(room / price, _lot(code)) if price and room > 0 else 0,
                     "max_buy_reason": "自选首仓：单只上限/现金底线/交易仓预算三者取小", "advisory": {}}
    for c in core_list:  # 长线候选（非持仓）
        if c["code"] not in out and c.get("sleeve") == "candidate":
            out[c["code"]] = {"code": c["code"], "name": c.get("name"), "held": False, "sleeve": "core", "price": c.get("price"),
                              "prev_close": None, "limit_up": None, "limit_down": None, "lot": _lot(c["code"]), "shares": 0,
                              "max_sell_qty": 0, "max_buy_qty": c["limits"]["max_buy_qty"],
                              "max_buy_reason": c["limits"]["max_buy_reason"], "advisory": c["advisory"]}
    return out


# ---------------------------------------------------------------- 盘前

def _clean_levels(res):
    keep = {k: v for k, v in res.items() if k not in ("core", "open_trades")}
    for x in keep.get("levels") or []:
        x["supports"] = [list(s) for s in x.get("supports") or []]
        x["resistances"] = [list(s) for s in x.get("resistances") or []]
    for x in keep.get("watch_levels") or []:
        x["supports"] = [list(s) for s in x.get("supports") or []]
        x["resistances"] = [list(s) for s in x.get("resistances") or []]
    return keep


# ---------------------------------------------------------------- 两仓 1:1 额度（执行计划优先）

SLEEVE_NAME = {"core": "长线仓", "trade": "短线仓"}


def apply_sleeve_rooms(limits: dict, snap: dict, plans: dict, params: dict) -> dict:
    """两仓额度 = 总资产 × sleeves.<仓>.budget_frac（rules_params.json，1:1）。归属：执行计划的 sleeve 优先，其次规则引擎分类。
    就地把每个标的的 max_buy_qty 裁到所属仓余额以内（未持仓的另受现金底线、单只上限约束）；返回两仓额度摘要。"""
    from fw import plans as PL
    acc = snap.get("account") or {}
    TA, cash = _f(acc.get("total_assets")), _f(acc.get("cash_available")) or 0
    sz = (params.get("auto") or {}).get("sizing") or {}
    sc = params.get("sleeves") or {}
    value = {"core": 0.0, "trade": 0.0}
    for code, L in limits.items():
        L["sleeve"] = PL.sleeve_of(code, plans, L.get("sleeve") if L.get("sleeve") in ("core", "trade") else
                                   ("core" if L.get("sleeve") == "candidate" else "trade"))
        if L.get("held"):
            value[L["sleeve"]] += (_f(L.get("shares")) or 0) * (_f(L.get("price")) or 0)
    out = {}
    for s in ("core", "trade"):
        frac = _f((sc.get(s) or {}).get("budget_frac"))
        budget = frac * TA if frac is not None and TA else None
        out[s] = {"budget_frac": frac, "budget_yuan": round(budget) if budget is not None else None, "value_yuan": round(value[s]),
                  "room_yuan": round(budget - value[s]) if budget is not None else None}
    cash_room = cash - sz.get("cash_floor", 0) * (TA or 0)
    pos_cap = sz.get("position_cap", 0.2) * TA if TA else 0
    for code, L in limits.items():
        price, lot = _f(L.get("price")), int(L.get("lot") or _lot(code))
        room = out[L["sleeve"]]["room_yuan"]
        L["sleeve_room_yuan"] = room
        if not price or room is None:
            continue
        if room <= 0:
            if (L.get("max_buy_qty") or 0) > 0 or not L.get("held"):
                L["max_buy_qty"] = 0
                L["max_buy_reason"] = (f"{SLEEVE_NAME[L['sleeve']]}额度已满（预算 {out[L['sleeve']]['budget_yuan']}，"
                                       f"市值 {out[L['sleeve']]['value_yuan']}）：只卖不买（做T 不受影响）")
            continue
        if L.get("held"):
            cap = _round_lot(room / price, lot)
            if (L.get("max_buy_qty") or 0) > cap:
                L["max_buy_qty"], L["max_buy_reason"] = cap, f"{SLEEVE_NAME[L['sleeve']]}余额 {room} 元（整手）"
        else:
            parts = {f"{SLEEVE_NAME[L['sleeve']]}余额": room, "可用现金（扣现金底线）": cash_room, "单只上限": pos_cap}
            amt = min(parts.values())
            L["max_buy_qty"] = _round_lot(amt / price, lot) if amt > 0 else 0
            L["max_buy_reason"] = f"未持仓首仓：{min(parts, key=parts.get)} 三者取小（整手）"
    return out


def _thesis_state(snap):
    items = {}
    for p in snap.get("positions") or []:
        t = p.get("thesis") or {}
        items[str(p.get("code"))] = {"name": p.get("position_name") or p.get("name"), "stance": p.get("stance"),
                                     "stale": t.get("stale") or [], "invalid": t.get("invalid") or [],
                                     "missing": bool(t.get("missing")), "premises": t.get("premises") or [],
                                     "proposal": t.get("proposal"), "changed": t.get("changed"), "reverted": t.get("reverted")}
    return {"items": items}


def _eval_summary(trade_date):
    d = C.compact_date(trade_date)
    files = sorted(f for f in glob.glob(os.path.join(C.ROOT, "data", "report", "eval", "*.json"))
                   if os.path.basename(f)[:8] < d)
    if not files:
        return {"date": None, "summary": None}
    obj = C.load_json(files[-1], {})
    keep = {k: obj.get(k) for k in ("date", "summary", "by_type", "by_rule", "stats", "groups", "totals") if k in obj}
    return {"date": os.path.basename(files[-1])[:8], "summary": keep or {k: obj[k] for k in list(obj)[:8]}}


def compute_premarket(trade_date, job_run_id=None) -> dict:
    ap, cv, se, st, mr = _engines()
    pack = DailyPack(trade_date, job_run_id)
    snap = assemble_snapshot(trade_date)
    if not snap["positions"]:
        pack.mark("levels", "failed", note="没有可用持仓行情")
        raise DataNotReady(["securities"])
    params = st.load_params()
    day = C.compact_date(trade_date)
    auto = ap.load_auto(params, day)

    reg = {"market_regime": mr.classify(snap.get("market_flow") or {}), "pulse": se.classify_pulse(snap, params),
           "auto": se.auto_info(auto, params)}
    pack.write_json("compute/regime.json", "regime", C.load_json_text(reg), name="regime")

    res = se.premarket_levels(snap, params)
    levels = _clean_levels(res)
    pack.write_json("compute/levels.json", "levels", C.load_json_text(levels), name="levels")

    core_status = res.get("core") or cv.status(params, snap, day)
    core_list = core_items(core_status, snap, params)
    core_doc = {"enabled": bool(core_status.get("enabled")), "health": core_status.get("health"),
                "summary": core_status.get("summary"), "reviewed_at": core_status.get("reviewed_at"),
                "items": core_list}
    pack.write_json("compute/core_state.json", "core_state", C.load_json_text(core_doc), name="core_state",
                    errors=[] if core_status.get("enabled") else [{"item": "core", "error": (core_status.get("health") or {}).get("note") or "长线估值不可用（安全态）"}])

    pr = core_status.get("portfolio_risk") or {}
    pack.write_json("compute/risk_state.json", "risk_state", C.load_json_text({
        "portfolio_risk": pr, "advisory_only": True,
        "core_risk": [{"code": i["code"], "name": i.get("name"), "risk": i.get("risk")} for i in core_status.get("items") or []
                      if i.get("sleeve") == "core"]}), name="risk_state")

    limits = build_limits(snap, levels, core_list, params)
    from fw import plans as PL
    watch_codes = {str(w.get("code")) for w in snap.get("watchlist") or []}
    plan_res = PL.refresh(trade_date, snap.get("positions") or [], watch_codes, limits, {c["code"]: c for c in core_list}, job_run_id)
    sleeves = apply_sleeve_rooms(limits, snap, (PL.snapshot(trade_date) or {}).get("plans") or {}, params)
    pack.write_json("compute/sleeves.json", "sleeves", C.load_json_text(sleeves), name="sleeves", critical=False)
    pack.write_json("compute/limits.json", "levels", C.load_json_text({"levels": [
        {"code": k, "price": v["price"], "supports": [], "resistances": [], **{kk: vv for kk, vv in v.items() if kk not in ("code", "price")}}
        for k, v in limits.items()]}), name="limits", critical=True)
    pack.write_json("compute/thesis_state.json", "thesis_state", C.load_json_text(_thesis_state(snap)), name="thesis_state")
    pack.write_json("compute/eval_summary.json", "eval_summary", C.load_json_text(_eval_summary(trade_date)), name="eval_summary")
    return {"positions": len(snap["positions"]), "core_items": len(core_list), "limits": len(limits),
            "core_enabled": bool(core_status.get("enabled")), "regime": (reg["market_regime"] or {}).get("regime"),
            "pulse": (reg["pulse"] or {}).get("level"), "plans": plan_res, "sleeves": sleeves}


# ---------------------------------------------------------------- 数据门

def data_gate(trade_date, job_run_id=None, max_account_age_days=7) -> dict:
    """关键数据缺失 → 抛 DataNotReady（下游不执行）；非关键缺失 → 降级标记。"""
    pack = DailyPack(trade_date, job_run_id)
    m = pack.manifest()
    ds = m["datasets"]
    missing, degraded = [], []
    for name in ("account", "securities", "core_state", "risk_state", "levels", "limits"):
        st_ = (ds.get(name) or {}).get("status", "missing")
        if st_ in ("missing", "failed"):
            missing.append(name)
    for name, e in ds.items():
        if e.get("critical") and name.startswith("securities/") and e.get("status") in ("failed", "missing"):
            missing.append(name)
        elif not e.get("critical") and e.get("status") in ("failed", "missing"):
            degraded.append(name)
        elif e.get("status") == "partial":
            degraded.append(f"{name}(部分缺失)")
    acc = pack.read("account.json") or {}
    if acc.get("age_days") is not None and acc["age_days"] > max_account_age_days:
        missing.append(f"account(已 {acc['age_days']} 天未更新)")
    elif acc.get("age_days"):
        degraded.append(f"account(确认于 {acc['age_days']} 天前)")
    core = pack.read("compute/core_state.json") or {}
    if core and not core.get("enabled"):
        degraded.append("core_state(估值安全态)")
    for name in ("research",):
        if ds.get(name, {}).get("status") in ("failed", "missing"):
            degraded.append(name)
    gate = {"checked_at": C.iso(), "missing_critical": missing, "degraded": sorted(set(degraded))}
    pack.set_gate(not missing, gate)
    if missing:
        raise DataNotReady(missing)
    return gate


# ---------------------------------------------------------------- 盘中

def compute_intraday(trade_date, slot, job_run_id=None, seen=None) -> dict:
    """规则引擎跑一遍（不记录），候选 → 触发器观察；与当天已出现过的触发器去重（seen）。"""
    ap, cv, se, st, mr = _engines()
    pack = DailyPack(trade_date, job_run_id)
    snap = intraday_snapshot(trade_date, slot)
    if not snap:
        raise DataNotReady([f"intraday/{slot}"])
    params = st.load_params()
    res = se.run(snap, params, record=False, source="fw")
    trig = []
    lim = (params.get("dedup") or {}).get("price_change_pct", 1.0)
    seen = seen or {}
    for c in res.get("candidates") or []:
        code, typ = str(c.get("code")), c.get("type")
        price = _f(c.get("price"))
        prev = seen.get((code, typ))
        fresh = not (prev and price and abs(price / prev - 1) * 100 < lim)
        trig.append({"id": f"{C.compact_date(trade_date)}-{slot.replace(':', '')}-{code}-{typ}", "code": code,
                     "name": c.get("name"), "rule": c.get("rule") or typ, "type": typ,
                     "direction": "buy_side" if (c.get("side") or 0) > 0 else "sell_side" if (c.get("side") or 0) < 0 else "neutral",
                     "price": price, "zone": c.get("zone"),
                     "evidence": [c.get("reason") or ""] + [str(x) for x in c.get("flags") or []],
                     "ev": c.get("ev") or {k: (c.get("metrics") or {}).get(k) for k in ("ev_yuan", "win", "n") if (c.get("metrics") or {}).get(k) is not None} or None,
                     "status": "new" if fresh else "seen", "metrics": c.get("metrics"),
                     "system_size": c.get("qty"), "pair": c.get("pair")})
    for p in snap.get("positions") or []:  # 持仓异动（无规则触发也算）
        pct = _f(p.get("pct"))
        if pct is not None and abs(pct) >= 5:
            code = str(p.get("code"))
            key = (code, "move")
            fresh = key not in seen
            trig.append({"id": f"{C.compact_date(trade_date)}-{slot.replace(':', '')}-{code}-move", "code": code,
                         "name": p.get("position_name") or p.get("name"), "rule": "position_move", "type": "move",
                         "direction": "up" if pct > 0 else "down", "price": _f(p.get("price")), "zone": None,
                         "evidence": [f"持仓日内涨跌 {pct:+.2f}%"], "ev": None, "status": "new" if fresh else "seen",
                         "metrics": {"pct": pct}})
    wprice = {str(w.get("code")): _f(w.get("price")) for w in snap.get("watchlist") or []}
    pre_watch = (pack.read("compute/levels.json") or {}).get("watch_levels") or []
    levels = {"levels": [{"code": str(p.get("code")), "price": _f(p.get("price")), "sleeve": res.get("portfolio", {}).get("sleeves", {}).get(str(p.get("code")), "trade"),
                          "buy_room_yuan": None} for p in snap.get("positions") or []],
              "watch_levels": [{**w, "price": wprice.get(str(w["code"])) or w.get("price")} for w in pre_watch],
              "portfolio": res.get("portfolio") or {}}
    core_status = cv.status(params, snap, C.compact_date(trade_date))
    core_list = core_items(core_status, snap, params)
    limits = build_limits(snap, levels, core_list, params)
    from fw import plans as PL
    apply_sleeve_rooms(limits, snap, (PL.snapshot(trade_date) or {}).get("plans") or {}, params)
    doc = {"slot": slot, "triggers": trig,
           "suppressed": [{"code": s.get("code"), "type": s.get("type"), "status": s.get("status"), "reason": s.get("reason")}
                          for s in res.get("suppressed") or []]}
    tag = slot.replace(":", "")
    pack.write_json(f"compute/triggers_{tag}.json", "triggers", C.load_json_text(doc), name=f"triggers_{tag}", critical=False)
    pack.write_json(f"compute/limits_{tag}.json", "levels", C.load_json_text({"levels": [
        {"code": k, "price": v["price"], "supports": [], "resistances": [], **{kk: vv for kk, vv in v.items() if kk not in ("code", "price")}}
        for k, v in limits.items()]}), name=f"limits_{tag}", critical=False)
    pack.write_json(f"compute/regime_{tag}.json", "regime", C.load_json_text(
        {"market_regime": res.get("market_regime"), "pulse": res.get("market_pulse"), "auto": res.get("auto")}),
        name=f"regime_{tag}", critical=False)
    return {"slot": slot, "triggers": len(trig), "new": sum(t["status"] == "new" for t in trig)}


def limits_map(trade_date, slot=None) -> dict:
    pack = DailyPack(trade_date)
    rel = f"compute/limits_{slot.replace(':', '')}.json" if slot and slot != "premarket" else "compute/limits.json"
    doc = pack.read(rel) or pack.read("compute/limits.json") or {}
    return {x["code"]: x for x in doc.get("levels") or []}
