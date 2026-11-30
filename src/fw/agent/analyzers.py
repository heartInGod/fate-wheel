"""analyze 分支：模型请求对某个 lens（某只标的）做一次深入分析 → 用 prompts/analyzers/<名>.v1.md 调一次模型 → 分析卡。

分析卡作为观察返回给请求方，同时登记证据键 analysis.<code>.<lens>（并入聚合校验的 evidence_index）。
分析器提示词由用户持续优化；没有对应提示词的 lens 用通用模板 _generic.v1.md。
"""
from __future__ import annotations

import os
import threading

from fw import common as C
from fw.llm.loop import extract_json
from fw.signals import lenses as LZ
from fw.signals import registry as RG

ANALYZER_DIR = os.path.join(C.ROOT, "prompts", "analyzers")
MAX_PER_RUN = 6


def _prompt(entry) -> str:
    p = RG.analyzer_path(entry) if entry else None
    if not p or not os.path.exists(p):
        p = os.path.join(ANALYZER_DIR, "_generic.v1.md")
    with open(p, encoding="utf-8") as f:
        return f.read()


def raw_for(lens: str, code: str | None, trade_date: str) -> str:
    """该 lens 的原始明细（比信号卡更细；只读本地数据，不联网）。"""
    try:
        if not code:
            return ""
        if lens in ("security.trend_6m", "select.weekly_return", "select.volatility", "select.expected_return", "select.weekly_turnover"):
            rows = LZ.kline_rows(code, trade_date, 120)
            return "日K（最近 120 根，前复权）：\n" + "\n".join(
                f"{r.get('date')} o{r.get('open')} h{r.get('high')} l{r.get('low')} c{r.get('close')} v{r.get('volume')}" for r in rows)
        if lens in ("security.announcement", "select.event", "select.horizon_fit"):
            from fw.sources import archive
            from fw.collectors import archive_dirs
            archive_dirs()
            rows = archive.read_announcements(code, 60)
            text = "\n".join(f"- {r['date']} [{r.get('category')}] {r['title']}" for r in rows) or "近 60 天无公告"
            if lens == "select.horizon_fit":
                prof = os.path.join(archive_dirs()["profiles"], f"{archive.file_key(code)}.md")
                if os.path.exists(prof):
                    with open(prof, encoding="utf-8") as f:
                        text += "\n\n资料档案：\n" + f.read()[:4000]
            return text
        if lens in ("security.turnover_flow", "select.fund_flow"):
            from fw.daily import DailyPack
            s = DailyPack(trade_date).read(f"securities/{code}.json") or {}
            return C.dumps({k: s.get(k) for k in ("fund_flow_5d", "margin_3d", "fund_flow_today") if s.get(k)}, None)
    except Exception as e:  # noqa: BLE001
        return f"原始明细读取失败：{e}"
    return ""


class Analyzer:
    """一次决策运行内共享：限次、累计用量、记录产出的证据键。"""

    def __init__(self, client, trade_date: str, cards: dict, max_calls: int = MAX_PER_RUN):
        self.client, self.trade_date, self.cards = client, trade_date, cards
        self.max_calls, self.calls = max_calls, 0
        self.usage = {"input_tokens": 0, "output_tokens": 0, "cache_read_tokens": 0, "latency_ms": 0, "calls": 0}
        self.keys: set = set()
        self.results: list = []
        self._lock = threading.Lock()
        self._reg = RG.by_id()

    def _card(self, lens, code):
        if code:
            return next((c for c in (self.cards.get("securities") or {}).get(code) or [] if c["lens"] == lens), None)
        return next((c for c in self.cards.get("market") or [] if c["lens"] == lens), None)

    def __call__(self, analyses: list[dict]) -> list[dict]:
        out = []
        for a in analyses:
            lens, code = a["lens"], a.get("code")
            key = LZ.ev_key(code, lens).replace("sig.", "analysis.", 1)
            with self._lock:
                if self.calls >= self.max_calls:
                    out.append({"lens": lens, "code": code, "ok": False, "error": f"本次运行分析器已达上限 {self.max_calls} 次"})
                    continue
                self.calls += 1
            entry = self._reg.get(lens)
            if not entry:
                out.append({"lens": lens, "code": code, "ok": False, "error": f"注册表里没有 {lens}"})
                continue
            card = self._card(lens, code)
            body = (f"# 待分析信号：{entry.get('lens')}（{lens}）标的 {code or '大盘'}，交易日 {self.trade_date}\n\n"
                    f"## 信号卡\n{C.dumps(card, None) if card else '（本次运行没有这张卡）'}\n\n"
                    f"## 原始明细\n{raw_for(lens, code, self.trade_date) or '（无更多明细）'}\n")
            try:
                comp = self.client.complete(_prompt(entry), [{"role": "user", "content": body}])
                with self._lock:
                    for k in ("input_tokens", "output_tokens", "cache_read_tokens", "latency_ms"):
                        self.usage[k] += getattr(comp, k, 0) or 0
                    self.usage["calls"] += 1
                res = extract_json(comp.text)
                analysis = {"conclusion": str(res.get("conclusion") or "")[:400], "direction": res.get("direction"),
                            "confidence": res.get("confidence"), "points": [str(x)[:160] for x in (res.get("points") or [])][:6]}
            except Exception as e:  # noqa: BLE001
                out.append({"lens": lens, "code": code, "ok": False, "error": f"分析器失败：{type(e).__name__}: {str(e)[:160]}"})
                continue
            with self._lock:
                self.keys.add(key)
                self.results.append({"key": key, "lens": lens, "code": code, **analysis})
            out.append({"lens": lens, "code": code, "ok": True, "evidence_key": key, "analysis": analysis})
        return out
