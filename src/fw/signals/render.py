"""信号卡 → 上下文 Markdown。三档都渲染：unchanged 一行标记、brief 摘要、full 摘要 + 事实明细。"""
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


def evidence_keys(cards: list[dict]) -> set:
    return {k for c in cards for k in c.get("evidence_keys") or []}
