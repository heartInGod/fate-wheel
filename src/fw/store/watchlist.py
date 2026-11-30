"""观察池落盘（watchlist_selection_design.md 第 7 节）：在一个事务里整体替换 fw.db 的 watchlist 表
（新名单 active=1，落选的旧行置 active=0 保留可追溯）+ 写 data/watchlist/history/<选股日>.json
（候选、逐只结论、入选 / 淘汰、两仓额度，可回溯）。

来源写 weekly-select-YYYYMMDD，关注要点写仓位、兑现周期与理由摘要。fw.sources.watchlist.watchlist() 只读当前名单。
影子模式写 shadow_dir/fw.db 与 shadow_dir/watchlist/history/，不碰线上名单。
"""
from __future__ import annotations

import os

from fw import common as C
from fw import schema as SC


def paths() -> tuple[str | None, str]:
    """(db 路径, history 目录)；db 路径为 None 表示线上 fw.db。"""
    if C.is_shadow():
        base = C.abspath(C.system_config()["shadow_dir"])
        return os.path.join(base, "fw.db"), os.path.join(base, "watchlist", "history")
    return None, os.path.join(C.ROOT, "data", "watchlist", "history")


def write_watchlist(rows: list[dict], history: dict, db_path: str | None = None, history_dir: str | None = None) -> dict:
    """rows: [{code,name,industry,added,source,focus}]；history 按 fw/watchlist_history 校验。"""
    from fw.store import db, ledger
    dp, hd = paths()
    dp, hd = db_path or dp, history_dir or hd
    SC.validate(history, "fw/watchlist_history")
    with db.session(dp) as conn:
        n = ledger.replace_watchlist(conn, rows)
    hp = os.path.join(hd, f"{history['select_date']}.json")
    C.write_json_atomic(hp, history)
    return {"db": C.relpath(dp or db.db_path()), "history": C.relpath(hp), "rows": n}
