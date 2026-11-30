"""股票代码 → 「名称[代码]」：分析日志在控制台展示、通知发送前统一标注（不改日志原文件）。

名称来源（越靠前越优先）：持仓台账、执行计划、观察池、长线复查 core_auto.json、全市场快照（cache 里最近一次，A 股）。
只标注能查到名称的 6 位代码；以下情况不动：
  - 信号 / 计划键里的代码（sig.159327.tech_levels、plan.605090.x1）
  - 已经是「[代码]」的
  - 明显是数量的数字（前面是单独的「入 / 出 / 约 / 共 / 计」，或后面紧跟 元 / 股 / 份 / 万 / 亿 / % / 步 / 次）
已带名称的写法统一改成「名称[代码]」：「名称 代码」「名称代码」「名称（代码）」「代码 名称」。
"""
from __future__ import annotations

import json
import os
import re
import time

from fw import common as C

_CACHE = {"at": 0.0, "map": {}}
TTL = 120

_CODE = re.compile(r"(?<![0-9A-Za-z_.\[])(\d{6})(?![0-9A-Za-z_\]])")
_QTY_BEFORE = re.compile(r"(?<![\u4e00-\u9fff])(入|出|约|共|计)\s*$")   # 「token 入 271027」；「卖出 159327」不算
_QTY_AFTER = re.compile(r"^\s*(元|股|份|万|亿|%|步|次)")


def name_map(force=False) -> dict:
    if not force and time.time() - _CACHE["at"] < TTL and _CACHE["map"]:
        return _CACHE["map"]
    m = {}

    def add(code, name):
        code, name = str(code or "").strip(), str(name or "").strip()
        if re.fullmatch(r"\d{6}", code) and name and name != code and code not in m:
            m[code] = name
    try:
        from fw.sources.holdings import holdings
        for h in holdings():
            add(h.get("code"), h.get("name"))
    except Exception:  # noqa: BLE001
        pass
    try:
        from fw import plans as PL
        for code, p in ((PL.load() or {}).get("plans") or {}).items():
            add(code, p.get("name"))
    except Exception:  # noqa: BLE001
        pass
    try:
        from fw.sources import watchlist as wl
        for w in wl.watchlist():
            add(w.get("code"), w.get("name"))
    except Exception:  # noqa: BLE001
        pass
    try:
        core = C.load_json(os.path.join(C.ROOT, "data", "derived", "core_auto.json"), {}) or {}
        for r in core.get("advice") or []:
            add(re.sub(r"\D", "", str(r.get("code") or "")), r.get("name"))
    except Exception:  # noqa: BLE001
        pass
    try:
        from fw.sources import universe as U
        for r in (U.latest_snapshot() or {}).get("rows") or []:
            add(r.get("code"), r.get("name"))
    except Exception:  # noqa: BLE001
        pass
    _CACHE.update(at=time.time(), map=m)
    return m


def annotate(text: str, names: dict | None = None) -> str:
    if not text:
        return text
    names = name_map() if names is None else names
    out, pos = [], 0
    for mt in _CODE.finditer(text):
        code = mt.group(1)
        name = names.get(code)
        if not name:
            continue
        s, e = mt.span()
        if s < pos:
            continue
        before, after = text[pos:s], text[e:]
        if _QTY_BEFORE.search(text[max(0, s - 4):s]) or _QTY_AFTER.match(after):
            continue
        # 「名称 代码」「名称代码」「名称（代码）」「名称(代码)」
        mb = re.search(re.escape(name) + r"\s*[（(]?\s*$", before)
        if mb:
            close = re.match(r"\s*[）)]", after) if re.search(r"[（(]\s*$", before) else None
            out.append(before[:mb.start()] + f"{name}[{code}]")
            pos = e + (close.end() if close else 0)
            continue
        # 「代码 名称」
        ma = re.match(r"\s*" + re.escape(name), after)
        if ma:
            out.append(before + f"{name}[{code}]")
            pos = e + ma.end()
            continue
        out.append(before + f"{name}[{code}]")
        pos = e
    out.append(text[pos:])
    return "".join(out)
