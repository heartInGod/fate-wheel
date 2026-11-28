"""系统函数注册表：模型在 fw/turn 里「请求」，系统校验参数、检查调用上限、执行、截断。全部只读。

每个函数声明：参数 schema、单次决策调用上限、返回字符上限、可用任务。
超出上限 / 未授权 / 参数不合法 → 返回 {"ok": false, "error": ...}，不执行。
"""
from __future__ import annotations

import datetime as dt
import os
from dataclasses import dataclass
from typing import Callable

from fw import common as C
from fw import schema as SC

CODE_ARG = {"type": "string", "pattern": r"^[0-9]{4,6}(\.HK)?$"}


@dataclass
class Fn:
    name: str
    desc: str
    args: dict
    impl: Callable
    max_calls: int
    max_chars: int
    tasks: tuple = ("premarket", "intraday", "review", "weekly")


def _clip_text(s: str, n: int):
    return (s[:n], True) if len(s) > n else (s, False)


# ---------------------------------------------------------------- 实现（ctx 提供 trade_date / slot）

def _read_announcement(ctx, code, days=30):
    from datasources import archive
    from fw.collectors import archive_dirs
    archive_dirs()
    rows = archive.read_announcements(code, int(days))
    if not rows:
        return f"{code} 近 {days} 天本地公告档案无记录"
    return "\n".join(f"- {r['date']} [{r.get('category')}] {r['title']}（{r.get('source')}，收录 {r.get('seen')}）{r.get('url')}" for r in rows)


def _read_profile(ctx, code):
    from datasources import archive
    from fw.collectors import archive_dirs
    dirs = archive_dirs()
    path = os.path.join(dirs["profiles"], f"{archive.file_key(code)}.md")
    if not os.path.exists(path):
        return f"{code} 没有本地资料档案（不联网补抓）"
    with open(path, encoding="utf-8") as f:
        return f.read()


def _get_kline(ctx, code, n=60):
    from datasources import quotes
    rows, at = quotes.cached_kline(code)
    if not rows:
        return f"{code} 没有本地 K 线缓存（不联网补抓）"
    end = C.compact_date(ctx["trade_date"])
    rows = [r for r in rows if str(r.get("date", "")).replace("-", "")[:8] <= end][-int(n):]
    closes = [C.to_float(r.get("close")) for r in rows if C.to_float(r.get("close"))]
    head = (f"{code} 日K {len(rows)} 根（前复权，缓存于 {at}）；区间最高 {max(C.to_float(r.get('high')) or 0 for r in rows):g}"
            f" 最低 {min(C.to_float(r.get('low')) or 1e18 for r in rows):g}；首收 {closes[0] if closes else '-'} 末收 {closes[-1] if closes else '-'}")
    body = "\n".join(f"{r.get('date')} o{r.get('open')} h{r.get('high')} l{r.get('low')} c{r.get('close')} v{r.get('volume')}" for r in rows)
    return head + "\n" + body


def _get_advice_history(ctx, code, days=10):
    from fw.store import db, records
    since = (dt.date.fromisoformat(ctx["trade_date"]) - dt.timedelta(days=int(days))).isoformat()
    with db.session() as conn:
        adv = records.advice_history(conn, code, since)
        ops = db.rows(conn, "SELECT trade_date, trade_time, side, qty, price, note FROM operations WHERE code=? AND trade_date>=? "
                            "ORDER BY trade_date, id", (code, since))
        legacy = db.rows(conn, "SELECT trade_date, payload FROM legacy_signal_events WHERE trade_date>=? AND payload LIKE ? "
                               "AND event IN ('decision','sent') ORDER BY trade_date, line_no", (since, f'%{code}%'))
    out = [f"建议（新系统）{len(adv)} 条："]
    out += [f"- {a['trade_date']} {a.get('task')}{(' ' + a['slot']) if a.get('slot') else ''} {a['action']} {a.get('qty')} "
            f"区间 {a.get('zone_lo')}~{a.get('zone_hi')} 校验 {a['validation']}；{(a.get('reason') or '')[:80]}" for a in adv[-20:]]
    out.append(f"成交 {len(ops)} 笔：")
    out += [f"- {o['trade_date']} {o.get('trade_time') or ''} {'买入' if o['side'] == 'buy' else '卖出'} {o['qty']:g} @ {o.get('price')}" for o in ops]
    if legacy:
        out.append(f"旧系统采纳/否决/发送记录 {len(legacy)} 条（最近 8 条）：")
        out += [f"- {r['trade_date']} {r['payload'][:160]}" for r in legacy[-8:]]
    return "\n".join(out)


def _get_intraday(ctx, code, slot):
    from fw.daily import DailyPack
    snap = DailyPack(ctx["trade_date"]).read(f"intraday/{str(slot).replace(':', '')}.json")
    if not snap:
        return f"{ctx['trade_date']} {slot} 没有时点快照"
    for p in snap.get("positions") or []:
        if str(p.get("code")) == str(code):
            keep = {k: p.get(k) for k in ("price", "pct", "high", "low", "open", "prev_close", "volume_ratio", "amplitude",
                                          "available", "quote_time", "premium_pct", "fund_flow_today", "announcements_today")}
            return C.dumps(keep, None)
    return f"{slot} 快照里没有 {code}"


REGISTRY: dict[str, Fn] = {
    "read_announcement": Fn("read_announcement", "读本地公告档案（近 days 天，默认 30）", {
        "type": "object", "additionalProperties": False, "required": ["code"],
        "properties": {"code": CODE_ARG, "days": {"type": "integer", "minimum": 1, "maximum": 365}}},
        _read_announcement, 10, 8000),
    "read_profile": Fn("read_profile", "读公司资料 / 基金档案（本地 Markdown）", {
        "type": "object", "additionalProperties": False, "required": ["code"], "properties": {"code": CODE_ARG}},
        _read_profile, 10, 6000, ("premarket", "review", "weekly")),
    "get_kline": Fn("get_kline", "补看更长日 K（本地缓存，n ≤ 250）", {
        "type": "object", "additionalProperties": False, "required": ["code"],
        "properties": {"code": CODE_ARG, "n": {"type": "integer", "minimum": 5, "maximum": 250}}},
        _get_kline, 15, 9000),
    "get_advice_history": Fn("get_advice_history", "该标的近 days 天的建议、校验结果与成交", {
        "type": "object", "additionalProperties": False, "required": ["code"],
        "properties": {"code": CODE_ARG, "days": {"type": "integer", "minimum": 1, "maximum": 60}}},
        _get_advice_history, 15, 6000),
    "get_intraday": Fn("get_intraday", "当日某个时点快照里的单标的数据（slot 如 10:15）", {
        "type": "object", "additionalProperties": False, "required": ["code", "slot"],
        "properties": {"code": CODE_ARG, "slot": {"type": "string", "pattern": r"^\d{2}:?\d{2}$"}}},
        _get_intraday, 15, 3000, ("intraday", "review")),
}


class FunctionRunner:
    def __init__(self, task: str, ctx: dict, registry: dict | None = None):
        self.task, self.ctx = task, ctx
        self.fns = {k: v for k, v in (registry or REGISTRY).items() if task in v.tasks}
        self.counts: dict[str, int] = {}
        self.total = 0

    def names(self) -> list[str]:
        return sorted(self.fns)

    def catalog(self) -> str:
        lines = []
        for f in self.fns.values():
            props = f.args.get("properties") or {}
            req = set(f.args.get("required") or [])
            sig = ", ".join(f"{k}{'' if k in req else '?'}" for k in props)
            lines.append(f"- {f.name}({sig})：{f.desc}；本次最多调用 {f.max_calls} 次，返回最多 {f.max_chars} 字符")
        return "\n".join(lines)

    def execute(self, req: dict) -> dict:
        rid, name, args = req.get("id"), req.get("fn"), req.get("args") or {}
        base = {"id": rid, "fn": name}
        f = self.fns.get(name)
        if not f:
            return {**base, "ok": False, "error": f"未授权的函数 {name}；本任务可用：{', '.join(self.names())}"}
        errs = SC.errors(args, schema=f.args)
        if errs:
            return {**base, "ok": False, "error": "参数不合法：" + "；".join(errs)}
        n = self.counts.get(name, 0)
        if n >= f.max_calls:
            return {**base, "ok": False, "error": f"{name} 已达本次调用上限 {f.max_calls} 次"}
        self.counts[name] = n + 1
        self.total += 1
        try:
            text = f.impl(self.ctx, **args)
        except Exception as e:  # noqa: BLE001
            return {**base, "ok": False, "error": f"执行失败：{type(e).__name__}: {str(e)[:200]}"}
        text, trunc = _clip_text(str(text), f.max_chars)
        return {**base, "ok": True, "truncated": trunc, "data": text}
