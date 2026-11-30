"""校验器：LLM 输出后、落库前逐条检查硬约束。只管「能不能做」，不管「该不该做」。

输入：decision（已通过 fw/decision schema）、limits（compute/limits*.json 的逐标的上限）、
      evidence_index（上下文包可引用的键）、sent_today（当天已发建议，判断方向冲突）、thesis（前提表）。
输出：ValidationResult —— 每条 action 的 validation=pass/clipped/rejected + note + flags，
      accepted=无 rejected；feedback 给模型修改用。
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field

MAX_ZONE_DIST = 0.15
BUY_ACTIONS = ("buy",)
SELL_ACTIONS = ("sell",)
NO_QTY_ACTIONS = ("hold", "no_add", "watch")
RISK_WORDS = ("风险", "预算", "超预算", "risk")


@dataclass
class ValidationResult:
    actions: list = field(default_factory=list)       # 校验后的 action（含 validation / validation_note / flags / qty_before_clip）
    thesis_updates: list = field(default_factory=list)
    stance_updates: list = field(default_factory=list)
    dropped_updates: list = field(default_factory=list)
    accepted: bool = True
    feedback: list = field(default_factory=list)

    @property
    def counts(self):
        c = {"pass": 0, "clipped": 0, "rejected": 0}
        for a in self.actions:
            c[a["validation"]] += 1
        return c


def _f(v):
    try:
        return None if v is None else float(v)
    except (TypeError, ValueError):
        return None


def _floor_lot(q, lot):
    return int(math.floor((q or 0) / lot) * lot)


def _evidence_ok(item: str, index: set) -> bool:
    key = re.split(r"[=:：\s（(]", item.strip(), maxsplit=1)[0].strip().strip("[]")
    if not key:
        return False
    if key in index:
        return True
    return any(k.startswith(key + ".") or key.startswith(k + ".") for k in index)


def _direction(a):
    if a["action"] in BUY_ACTIONS:
        return 1
    if a["action"] in SELL_ACTIONS:
        return -1
    return 0


def check(decision: dict, limits: dict, evidence_index=(), sent_today=(), thesis_items=None,
          held_codes=None) -> ValidationResult:
    res = ValidationResult()
    index = set(evidence_index or [])
    sent_dir = {}
    for s in sent_today or []:
        d = 1 if s.get("action") == "buy" else -1 if s.get("action") == "sell" else 0
        if d:
            sent_dir.setdefault(str(s.get("code")), set()).add(d)
    seen = set()
    for raw in decision.get("actions") or []:
        a = dict(raw)
        code = str(a.get("code"))
        flags, notes = list(a.get("plan_flags") or []), []   # 模型的计划标记（overdue_exit / plan_pause / plan_resume）一并留痕
        a["validation"], a["qty_before_clip"] = "pass", None
        L = limits.get(code)

        def reject(msg):
            a["validation"] = "rejected"
            notes.append(msg)

        if (code, a["action"]) in seen:
            reject("同一标的同一动作重复出现")
        seen.add((code, a["action"]))
        if not L and a["action"] not in NO_QTY_ACTIONS:   # 不带数量的观察类结论不需要上限
            reject(f"{code} 不在上限表里（无持仓/观察池可买上限），不能给 {a['action']}")
        if a["action"] in NO_QTY_ACTIONS:
            if a.get("qty"):
                notes.append(f"{a['action']} 不带数量，qty {a['qty']}→0")
                a["qty"] = 0
        elif L and a["validation"] != "rejected":
            price = _f(L.get("price"))
            lot = int(L.get("lot") or 100)
            qty = _f(a.get("qty")) or 0
            zone, back = a.get("zone"), a.get("back_zone")
            # ---- 价格区间
            if not zone:
                reject(f"{a['action']} 必须给出价格区间 zone")
            else:
                lo, hi = min(zone), max(zone)
                up, dn = _f(L.get("limit_up")), _f(L.get("limit_down"))
                if (up and hi > up + 1e-9) or (dn and lo < dn - 1e-9):
                    reject(f"区间 {lo}~{hi} 超出涨跌停 {dn}~{up}")
                elif price and (abs(lo / price - 1) > MAX_ZONE_DIST or abs(hi / price - 1) > MAX_ZONE_DIST):
                    reject(f"区间 {lo}~{hi} 离现价 {price} 超过 {MAX_ZONE_DIST:.0%}")
            # ---- 做T
            if a["action"] == "t_pair" and a["validation"] != "rejected":
                if not back:
                    reject("t_pair 缺少反向区间 back_zone")
                else:
                    zlo, zhi, blo, bhi = min(zone), max(zone), min(back), max(back)
                    if not (bhi < zlo or blo > zhi):
                        reject(f"t_pair 的 back_zone {blo}~{bhi} 与 zone {zlo}~{zhi} 重叠，方向不明确")
                    elif price and (abs(blo / price - 1) > MAX_ZONE_DIST or abs(bhi / price - 1) > MAX_ZONE_DIST):
                        reject(f"back_zone 离现价超过 {MAX_ZONE_DIST:.0%}")
            # ---- 数量
            if a["validation"] != "rejected":
                if qty <= 0:
                    reject(f"{a['action']} 数量必须大于 0")
                elif a["action"] == "buy":
                    mb = int(_f(L.get("max_buy_qty")) or 0)
                    why = L.get("max_buy_reason") or ""
                    if mb <= 0 and "交易仓超预算" in why:
                        reject(f"交易仓超预算，不得买入（做T 除外）：{why}")
                    else:
                        q2 = _floor_lot(min(qty, mb), lot)
                        if q2 != qty:
                            a["qty_before_clip"] = qty
                            a["qty"] = q2
                            a["validation"] = "clipped"
                            notes.append(f"买入 {qty:g} → {q2}（上限 {mb}：{why}；整手 {lot}）")
                        if q2 <= 0:
                            a["action"] = "watch"
                            a["qty"] = 0
                            notes.append("可买为 0，降级为 watch")
                    adv = (L.get("advisory") or {}).get("portfolio_risk") or {}
                    if a["action"] == "buy" and adv.get("over_budget"):
                        flags.append("risk_over_budget")
                        text = (a.get("reason") or "") + (a.get("override_reason") or "")
                        if not any(w in text for w in RISK_WORDS):
                            flags.append("risk_unacknowledged")
                else:  # sell / t_pair
                    ms = int(_f(L.get("max_sell_qty")) or 0)
                    q2 = min(qty, ms)
                    if q2 != ms:  # 卖出全部可卖时允许零股；否则整手
                        q2 = _floor_lot(q2, lot)
                    if q2 != qty:
                        a["qty_before_clip"] = qty
                        a["qty"] = q2
                        a["validation"] = "clipped"
                        notes.append(f"{'卖出' if a['action'] == 'sell' else '做T'} {qty:g} → {q2}（今日可卖 {ms}，T+1 已推导；整手 {lot}）")
                    if q2 <= 0:
                        a["action"], a["qty"] = "hold", 0
                        notes.append("今日无可卖数量，降级为 hold")
        # ---- 方向冲突
        d = _direction(a)
        if d and a["validation"] != "rejected" and -d in sent_dir.get(code, set()) and not a.get("override_reason"):
            reject("与当天已发建议方向相反，且没有 override_reason")
        # ---- override 理由
        if a.get("vs_system") == "override" and not (a.get("override_reason") or "").strip():
            reject("vs_system=override 时必须填写 override_reason")
        # ---- 证据
        ev = a.get("evidence") or []
        bad = [e for e in ev if not _evidence_ok(str(e), index)] if index else []
        if bad:
            flags.append("unverified_evidence")
            notes.append("以下证据引用在上下文中不存在：" + "；".join(map(str, bad[:4])))
        if not ev and a["action"] not in NO_QTY_ACTIONS:
            flags.append("no_evidence")
        a["flags"] = flags
        a["validation_note"] = "；".join(notes) or None
        res.actions.append(a)
        if a["validation"] == "rejected":
            res.accepted = False
            res.feedback.append(f"{code} {raw.get('action')}：{a['validation_note']}")

    # ---- 前提与定位更新
    th = thesis_items or {}
    for u in decision.get("thesis_updates") or []:
        ps = {p.get("id") for p in (th.get(str(u["code"])) or {}).get("premises") or []}
        if ps and u["premise_id"] in ps:
            res.thesis_updates.append(u)
        else:
            res.dropped_updates.append({**u, "reason": "前提不存在"})
    held = set(held_codes or [])
    for u in decision.get("stance_updates") or []:
        if not held or str(u["code"]) in held:
            res.stance_updates.append(u)
        else:
            res.dropped_updates.append({**u, "reason": "不是持仓"})
    return res
