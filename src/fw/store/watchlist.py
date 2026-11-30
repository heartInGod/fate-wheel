"""观察池落盘（watchlist_selection_design.md 第 7 节）：原子替换 watchlist.csv（tmp + os.replace，先备份 .bak）
+ data/watchlist/history/<选股日>.json（候选、逐只结论、入选 / 淘汰、两仓额度，可回溯）。

列结构不变：代码,名称,行业,加入日期,来源,关注要点；来源写 weekly-select-YYYYMMDD，关注要点写仓位、兑现周期与理由摘要。
fw.sources.watchlist.watchlist() 的只读语义不变。影子模式写 shadow_dir/watchlist/，不碰线上名单。
"""
from __future__ import annotations

import csv
import io
import os
import shutil

from fw import common as C
from fw import schema as SC

COLUMNS = ["代码", "名称", "行业", "加入日期", "来源", "关注要点"]


def paths() -> tuple[str, str]:
    if C.is_shadow():
        base = os.path.join(C.abspath(C.system_config()["shadow_dir"]), "watchlist")
        return os.path.join(base, "watchlist.csv"), os.path.join(base, "history")
    from fw.sources import watchlist as wl
    return wl.WATCHLIST_CSV, os.path.join(os.path.dirname(wl.WATCHLIST_CSV), "history")


def write_watchlist(rows: list[dict], history: dict, csv_path: str | None = None, history_dir: str | None = None) -> dict:
    """rows: [{code,name,industry,added,source,focus}]；history 按 fw/watchlist_history 校验。"""
    cp, hd = paths()
    cp, hd = csv_path or cp, history_dir or hd
    SC.validate(history, "fw/watchlist_history")
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(COLUMNS)
    for r in rows:
        w.writerow([r["code"], r.get("name") or "", r.get("industry") or "", r.get("added") or "", r.get("source") or "",
                    " ".join(str(r.get("focus") or "").split())])
    os.makedirs(os.path.dirname(cp), exist_ok=True)
    bak = None
    if os.path.exists(cp):
        bak = cp + ".bak"
        shutil.copy2(cp, bak)
    C.write_text_atomic(cp, "\ufeff" + buf.getvalue())
    hp = os.path.join(hd, f"{history['select_date']}.json")
    C.write_json_atomic(hp, history)
    return {"csv": C.relpath(cp), "backup": C.relpath(bak) if bak else None, "history": C.relpath(hp), "rows": len(rows)}
