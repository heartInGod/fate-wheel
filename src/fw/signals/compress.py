"""信息压缩：unchanged / brief / full。

- unchanged：hash_fields 的取值与上次相同，且 numeric_delta 的数值变化都没到阈值 → 只传一行「未变化」+ as_of。
- brief：有变化但强度 < brief_strength → 传摘要（关键字段 + 强度 + 引用），由模型决定要不要下钻。
- full：强度达标或 always_full → 传完整卡。
压缩只作用于分析信号；账户、持仓、limits、执行计划、硬约束永远完整进入上下文（不经过这里）。
「上次」= 同一 lens + 标的最近一次传给模型的卡（跨时点、跨交易日）；状态存 data/derived/signal_state.json
（影子模式存 shadow_dir），每次判定写 fw.db 的 signal_state 表供复核。
"""
from __future__ import annotations

import json
import os

from fw import common as C


def state_path() -> str:
    if C.is_shadow():
        return os.path.join(C.abspath(C.system_config()["shadow_dir"]), "signal_state.json")
    return os.path.join(C.ROOT, "data", "derived", "signal_state.json")


def load_state(path: str | None = None) -> dict:
    return C.load_json(path or state_path(), {}) or {}


def save_state(state: dict, path: str | None = None):
    C.write_json_atomic(path or state_path(), state)


def _key(card) -> str:
    return f"{card['lens']}|{card.get('code') or ''}"


def card_hash(card: dict, entry: dict) -> str:
    facts = card.get("facts") or {}
    fields = (entry.get("compression") or {}).get("hash_fields")
    sub = {f: facts.get(f) for f in fields} if fields else facts
    return "sha256:" + C.sha256_text(json.dumps(sub, ensure_ascii=False, sort_keys=True, default=str))[:24]


def _delta_hit(facts: dict, prev: dict, rules: dict) -> str | None:
    for f, th in (rules or {}).items():
        a, b = C.to_float(facts.get(f)), C.to_float((prev or {}).get(f))
        if a is None or b is None:
            continue
        if th == "sign":
            if (a > 0) != (b > 0) and (a != 0 or b != 0):
                return f"{f} 正负反转（{b:g}→{a:g}）"
        elif abs(a - b) >= float(th):
            return f"{f} 变化 {a - b:+.2f}（阈值 {th}）"
    return None


def change_of(card: dict, entry: dict, prev: dict | None) -> str | None:
    """「信号变化」（写日志 ⚡ 标记、决定盘中是否发通知）：只看达到完整档（full）的卡。
    事件类（registry event=true）有新内容 → 新事件；其余 → 与上次方向不同才算（数值小幅刷新不算）。"""
    if card.get("compression") != "full" or entry.get("always_full"):
        return None
    if entry.get("event"):
        return "新事件"
    pd = (prev or {}).get("direction")
    if pd and pd != card.get("direction"):
        return f"方向 {pd}→{card.get('direction')}"
    return None


def compress(cards: list[dict], reg: dict, state: dict, *, trade_date: str, run_tag: str) -> list[dict]:
    """就地设置每张卡的 compression / source_hash / reason / prev_as_of / prev_direction / change，更新 state；返回审计行。"""
    audit = []
    for card in cards:
        e = reg.get(card["lens"]) or {}
        comp = e.get("compression") or {}
        h = card_hash(card, e)
        card["source_hash"] = h
        k = _key(card)
        prev = state.get(k)
        if prev and prev.get("trade_date") == trade_date and prev.get("run_tag") == run_tag:  # 同一时点重跑：和更早那次比
            prev = prev.get("before")
        facts = card.get("facts") or {}
        brief_at = float(comp.get("brief_strength", 0.35))
        if e.get("always_full"):
            level, why = "full", "always_full"
        elif prev and prev.get("hash") == h and not _delta_hit(facts, prev.get("numeric"), comp.get("numeric_delta")):
            level, why = "unchanged", f"与 {prev.get('trade_date')} {prev.get('run_tag')} 相同"
        else:
            hit = _delta_hit(facts, (prev or {}).get("numeric"), comp.get("numeric_delta")) if prev else None
            why = "首次" if not prev else (hit or "内容变化")
            level = "full" if card["strength"] >= brief_at else "brief"
            why += f"；强度 {card['strength']:.2f} {'≥' if level == 'full' else '<'} {brief_at}"
        card["compression"], card["reason"] = level, why
        card["prev_as_of"] = (prev or {}).get("as_of")
        card["prev_direction"] = (prev or {}).get("direction")
        card["change"] = change_of(card, e, prev)
        if level != "unchanged":
            state[k] = {"hash": h, "as_of": card.get("as_of"), "strength": card["strength"], "direction": card.get("direction"),
                        "trade_date": trade_date,
                        "run_tag": run_tag,
                        "numeric": {f: facts.get(f) for f in (comp.get("numeric_delta") or {})},
                        "before": {kk: vv for kk, vv in (prev or {}).items() if kk != "before"} or None}
        audit.append({"lens": card["lens"], "code": card.get("code") or "", "hash": h, "as_of": card.get("as_of"),
                      "compression": level, "strength": card["strength"], "reason": why})
    return audit


def save_audit(trade_date: str, run_tag: str, rows: list[dict]):
    try:
        from fw.store import db
        with db.session() as conn:
            conn.execute("DELETE FROM signal_state WHERE trade_date=? AND run_tag=?", (trade_date, run_tag))
            conn.executemany("INSERT INTO signal_state(trade_date, run_tag, lens, code, hash, as_of, compression, strength, "
                             "reason, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                             [(trade_date, run_tag, r["lens"], r["code"], r["hash"], r["as_of"], r["compression"],
                               r["strength"], r["reason"], C.iso()) for r in rows])
    except Exception:  # noqa: BLE001  审计失败不影响决策
        pass
