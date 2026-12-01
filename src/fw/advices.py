"""当天个股建议的展示与已读（控制台「持仓总览」）。

- 只列当天盘前 / 盘中的可操作建议：买入 / 卖出 / 做T，qty>0，未被校验拒绝（与飞书推送范围一致）。
- 已读按「交易日 + 股票 + 动作」记在 fw.db 的 advice_reads 表：同股同动作当天之后再出的建议直接归入已读，
  盘前 / 盘中通知也不再推送（fw.agent.tasks.decide）。动作变了（如买入→卖出）算新建议。次日重新开始。
- 同股同动作当天多次出现（盘中每个时点都会重给）只显示最新一条，带出现次数 times 与第一次出现时间 first_at。
- 排序：未读在前、已读在后，各自按建议时间倒序。
入口：控制台 GET /api/console/portfolio（advices 字段）、POST /api/advices/read。
"""
from __future__ import annotations

from fw import common as C
from fw.store.records import ADVICE_ACTIONABLE

ACTION_CN = {"buy": "买入", "sell": "卖出", "t_pair": "做T"}


def _date(trade_date=None) -> str:
    return C.norm_date(trade_date) if trade_date else C.today_str()


def _label(a) -> str:
    if a.get("task") == "premarket":
        return "盘前"
    return "盘中" + (f" {a['slot']}" if a.get("slot") else "")


def rows(trade_date=None, conn=None) -> dict:
    from fw.store import db, records
    d = _date(trade_date)

    def load(c):
        return records.today_advices(c, d), records.advice_read_keys(c, d)
    if conn is not None:
        advs, read = load(conn)
    else:
        with db.session() as c:
            advs, read = load(c)
    items = []
    for a in advs:
        items.append({
            "id": a["id"], "code": str(a["code"]), "name": a.get("name") or "", "action": a["action"],
            "action_cn": ACTION_CN.get(a["action"], a["action"]), "sleeve": a.get("sleeve"), "qty": a.get("qty"),
            "zone": [a["zone_lo"], a["zone_hi"]] if a.get("zone_lo") is not None else None,
            "back_zone": [a["back_lo"], a["back_hi"]] if a.get("back_lo") is not None else None,
            "reason": a.get("reason") or "", "validation": a.get("validation"), "validation_note": a.get("validation_note"),
            "flags": a.get("flags") or [], "confidence": a.get("confidence"), "task": a.get("task"), "slot": a.get("slot"),
            "at": a.get("created_at") or "", "label": _label(a), "sent": bool(a.get("sent")),
            "read": (str(a["code"]), a["action"]) in read,
        })
    items.sort(key=lambda x: (x["at"], x["id"]), reverse=True)
    latest = {}                                  # 同股同动作只留最新一条；times = 当天出现次数，first_at = 第一次出现时间
    for x in items:
        k = (x["code"], x["action"])
        if k in latest:
            latest[k]["times"] += 1
            latest[k]["first_at"] = x["at"]
        else:
            latest[k] = dict(x, times=1, first_at=x["at"])
    items = list(latest.values())
    items.sort(key=lambda x: x["read"])          # 稳定排序：未读在前，段内保持时间倒序
    n_read = sum(1 for x in items if x["read"])
    return {"date": d, "items": items, "unread": len(items) - n_read, "read": n_read}


def set_read(code, action=None, read: bool = True, trade_date=None, by: str = "console") -> dict:
    """标已读 / 未读。action 省略 = 这只股当天出现过的全部可操作动作。返回新的 rows()。"""
    from fw.store import db, records
    code = str(code or "").strip()
    if not code:
        raise ValueError("请给出股票代码")
    if action is not None and action not in ADVICE_ACTIONABLE:
        raise ValueError(f"动作只能是买入 / 卖出 / 做T（buy / sell / t_pair），收到：{action}")
    d = _date(trade_date)
    with db.session() as conn:
        have = {a["action"] for a in records.today_advices(conn, d) if str(a["code"]) == code}
        acts = [action] if action else sorted(have)
        if not have or (action and action not in have):
            what = ACTION_CN.get(action, "") if action else "可操作"
            raise ValueError(f"{d} 没有 {code} 的{what}建议")
        for a in acts:
            records.set_advice_read(conn, d, code, a, bool(read), by=by)
        return rows(d, conn)
