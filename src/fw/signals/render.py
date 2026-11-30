"""信号卡 → Markdown。

- cards_md：决策上下文，三档都渲染（unchanged 一行标记、brief 摘要、full 摘要 + 事实明细）。
- log_md：业务日志「本次信号」小节，列出本次进入模型视野的全部信号（⚡ = 信号变化）。
- changes：信号变化清单（大盘 + 持仓），供通知使用。
"""
from __future__ import annotations

import json

from fw.signals import registry as RG

_SKIP_FACTS = {"available"}


def _fmt(v):
    if isinstance(v, float):
        return f"{v:g}"
    if isinstance(v, (dict, list)):
        s = json.dumps(v, ensure_ascii=False, default=str)
        return s if len(s) <= 260 else s[:260] + "…"
    return str(v)


def card_md(card: dict, names: dict | None = None) -> list[str]:
    names = names if names is not None else {k: v.get("lens", k) for k, v in RG.by_id().items()}
    key = card["evidence_keys"][0]
    label = names.get(card["lens"], card["lens"])
    comp = card["compression"]
    if comp == "unchanged":
        return [f"- [{key}] {label}：未变化（as_of {card.get('prev_as_of') or card.get('as_of') or '-'}）— {card['summary'][:80]}"]
    head = f"- [{key}] {label}｜{'摘要' if comp == 'brief' else '完整'}｜强度 {card['strength']:.2f}｜{card['direction']}：{card['summary']}"
    out = [head]
    if comp == "full":
        facts = {k: v for k, v in (card.get("facts") or {}).items() if k not in _SKIP_FACTS and v not in (None, [], {})}
        if facts:
            out.append("  - 明细：" + "；".join(f"{k}={_fmt(v)}" for k, v in facts.items()))
    extra = [k for k in card["evidence_keys"][1:]]
    if extra:
        out.append("  - 可引用：" + "、".join(extra[:12]))
    return out


def cards_md(cards: list[dict]) -> list[str]:
    names = {k: v.get("lens", k) for k, v in RG.by_id().items()}
    lines = []
    if cards and all(c["compression"] == "unchanged" for c in cards):
        lines.append("- 本标的所有信号与上次相同（无新信号），由你判断维持、观察还是下钻")
    for c in cards:
        lines += card_md(c, names)
    return lines


def _label(card, names):
    return names.get(card["lens"], card["lens"])


def _log_line(card, names) -> str:
    mark = "⚡" if card.get("change") else ""
    tail = f"（变化：{card['change']}）" if card.get("change") else ""
    return (f"- {mark}[{card['evidence_keys'][0]}] {_label(card, names)}｜{'完整' if card['compression'] == 'full' else '摘要'}"
            f"｜强度 {card['strength']:.2f}｜{card['direction']}：{card['summary']}{tail}")


def log_md(doc: dict, held=()) -> list[str]:
    """业务日志的「本次信号」小节：大盘、持仓、观察池分组；有内容变化的卡逐张写（强度、方向、摘要），
    与上次相同的卡按标的合并成一行（内容见更早的日志）。"""
    if not doc:
        return []
    names = {k: v.get("lens", k) for k, v in RG.by_id().items()}
    market = doc.get("market") or []
    secs = doc.get("securities") or {}
    allc = market + [c for v in secs.values() for c in v]
    st = {k: sum(c["compression"] == k for c in allc) for k in ("full", "brief", "unchanged")}
    nchg = sum(1 for c in allc if c.get("change"))
    L = ["", f"### 本次信号（{len(allc)} 张：完整 {st['full']} / 摘要 {st['brief']} / 未变化 {st['unchanged']}；⚡ 信号变化 {nchg}）"]

    def block(cards):
        quiet = lambda c: not c.get("change") and c["strength"] == 0 and c["direction"] == "neutral"  # noqa: E731  如「无风险状态」
        out = [_log_line(c, names) for c in cards if c["compression"] != "unchanged" and not quiet(c)]
        none = [_label(c, names) for c in cards if c["compression"] != "unchanged" and quiet(c)]
        same = [_label(c, names) for c in cards if c["compression"] == "unchanged"]
        if none:
            out.append(f"- 无信号：{'、'.join(none)}")
        if same:
            out.append(f"- 未变化：{'、'.join(same)}")
        return out

    if market:
        L += ["", "**大盘**"] + block(market)
    held = {str(c) for c in held}
    for title, codes in (("持仓", [c for c in secs if c in held]), ("观察池 / 候选", [c for c in secs if c not in held])):
        if not codes:
            continue
        L += ["", f"**{title}**"]
        for code in codes:
            cards = secs[code]
            name = next((c.get("name") for c in cards if c.get("name")), code)
            L.append(f"- {name} {code}")
            L += ["  " + x for x in block(cards)]
    return L


def changes(doc: dict, held=()) -> list[dict]:
    """信号变化清单（大盘 + 持仓；观察池的变化只写日志，不单独触发通知）。"""
    if not doc:
        return []
    names = {k: v.get("lens", k) for k, v in RG.by_id().items()}
    held = {str(c) for c in held}
    cards = list(doc.get("market") or []) + [c for code, v in (doc.get("securities") or {}).items() if code in held for c in v]
    return [{"code": c.get("code"), "name": c.get("name") or "大盘", "lens": _label(c, names), "change": c["change"],
             "direction": c.get("direction"), "summary": c.get("summary") or ""} for c in cards if c.get("change")]


def evidence_keys(cards: list[dict]) -> set:
    return {k for c in cards for k in c.get("evidence_keys") or []}
