"""持仓数据：读取 fw.db 的持仓 / 账户（经 fw.store.ledger），并与实时行情合并。

持仓的「可用数量」是基准日快照，跨过交易日后会失真（T+1 解冻）；
ledger.holdings_rows(derive=True) 用 fw.sources.ops 按交易日历把它推进到今天。
"""
from fw.common import ROOT  # noqa: F401  其它模块沿用 from fw.sources.holdings import ROOT


def holdings(derive=True):
    """持仓清单 [{code, market, name, type, shares, available, cost, currency, stance, base_date}]。

    derive=True 时把「可用数量」按 T+1 规则推进到今天（见 fw.sources.ops）。
    """
    from fw.store import ledger
    return ledger.holdings_rows(derive=derive)


def account():
    """账户概况（最新一条账户快照）。"""
    from fw.store import ledger
    return ledger.account_row()


def merge_position(quote, h):
    """把持仓字段并入行情：数量、可用、成本、定位、市值、盈亏。"""
    q = dict(quote)
    q.update({"position_name": h.get("name"), "shares": h.get("shares"), "available": h.get("available"),
              "cost": h.get("cost"), "currency": h.get("currency"), "stance": h.get("stance"),
              "market_value": None, "pnl": None, "pnl_pct": None})
    # T+1 推导的附加信息（locked_today / available_derived / base_date 等）
    for k in ("locked_today", "available_derived", "base_available", "base_date"):
        if k in h:
            q[k] = h[k]
    p, s, c = q.get("price"), h.get("shares"), h.get("cost")
    if p is not None and s and c:
        q["market_value"] = round(s * p, 2)
        q["pnl"] = round(s * (p - c), 2)
        q["pnl_pct"] = round((p / c - 1) * 100, 2)
    return q
