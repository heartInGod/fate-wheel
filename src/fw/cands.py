"""手工候选名单：用户手动维护的一组 A 股个股，总是显示在控制台「候选区」。

- 存在 fw.db 的 watchlist 表里，来源记 manual（ledger.MANUAL_SOURCE），所以盯盘、动态阈值校准、长线复查都会覆盖它们；
  周度选股整体替换自选股时保留手工加入的股票，只能用 fw cand rm / 控制台移出。
- 候选区本来只放「通过长线准入且在买入区（或有政策分 / 景气档位变化）」的自选股；名单里的股票不论是否通过都显示，
  并在详情里列出没通过的条件。买入纪律不变：只有通过长线准入且进入买入区的才给买入建议（core_value.status）。
- 加入时用腾讯行情核对代码并补全股票名；只收 A 股个股（ETF、港股、北交所不进长线复查）。
入口：fw cand list|add|rm，控制台 GET /api/cands、POST /api/cands、POST /api/cands/remove。
"""
from __future__ import annotations

import re

from fw.sources._http import DataSourceError

STOCK_RE = re.compile(r"^(60|68|00|30)\d{4}$")


def _digits(code) -> str:
    return re.sub(r"\D", "", str(code or ""))


def rows(conn=None) -> list[dict]:
    """名单（加入顺序）：[{code, name, industry, added, source, focus}]。"""
    from fw.store import ledger
    return [w for w in ledger.watchlist_rows(conn) if w["source"] == ledger.MANUAL_SOURCE]


def codes(conn=None) -> set[str]:
    return {w["code"] for w in rows(conn)}


def _check(codes_in) -> list[str]:
    out = []
    for c in codes_in:
        d = _digits(c)
        if not STOCK_RE.match(d):
            raise ValueError(f"{c}：只支持沪深 A 股个股的 6 位代码（ETF、港股、北交所不进长线复查）")
        if d not in out:
            out.append(d)
    if not out:
        raise ValueError("请给出股票代码")
    return out


def add(codes_in, *, name: str = "", note: str = "", by: str = "cli") -> dict:
    """加入名单（已在名单里的只更新给出的字段）。返回 {added: [行], held: [已持仓的代码]}。
    单只加入时可以给 name；查不到行情又没给名称时报错（代码可能写错）。"""
    from fw.sources import quotes as Q
    from fw.store import db, ledger
    ds = _check(codes_in if isinstance(codes_in, (list, tuple)) else re.split(r"[\s,，、]+", str(codes_in).strip()))
    if name and len(ds) > 1:
        raise ValueError("一次加入多只时不能指定名称（名称自动从行情补全）")
    try:
        qs = {_digits(q["code"]): q for q in Q.realtime_quotes(ds)}
        net_err = None
    except DataSourceError as e:
        qs, net_err = {}, str(e)
    held = {_digits(h["code"]) for h in ledger.holdings_rows(derive=False)}
    out = []
    with db.session() as conn:
        for d in ds:
            q = qs.get(d) or {}
            nm = name or ("" if q.get("error") else q.get("name") or "")
            if not nm:
                old = next((w for w in ledger.watchlist_rows(conn) if w["code"] == d), None)
                nm = (old or {}).get("name") or ""
            if not nm:
                raise ValueError(f"{d}：查不到行情（{net_err or '代码可能有误'}），请核对代码，或用 --name 指定名称")
            out.append(ledger.add_watch(conn, d, name=nm, focus=note, by=by))
    return {"added": out, "held": [d for d in ds if d in held]}


def remove(codes_in, *, by: str = "cli") -> dict:
    """移出名单。只移出手工加入的；周度选股选进来的不在名单里，返回「不在手工候选名单」。"""
    from fw.store import db, ledger
    ds = _check(codes_in if isinstance(codes_in, (list, tuple)) else re.split(r"[\s,，、]+", str(codes_in).strip()))
    res = {}
    with db.session() as conn:
        mine = codes(conn)
        for d in ds:
            res[d] = "已移出" if d in mine and ledger.remove_watch(conn, d, by=by) else "不在手工候选名单"
    return res
