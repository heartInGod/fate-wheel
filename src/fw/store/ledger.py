"""台账：fw.db 是持仓、账户、成交、自选股的唯一真源；本模块是统一读写入口。

读取：holdings_rows() / account_row() / operations_rows() / watchlist_rows()，返回上层沿用的结构（英文键）。
写入：add_operation()（fw record-op / fw store op add）、add_account_snapshot()（fw store account set）、
     set_holding() / remove_holding()（fw store holding ...，按券商快照维护）、set_stance()（fw thesis apply/revert）、
     replace_watchlist()（周度选股）。持仓每次变化都写 holdings_history。
文件同步：thesis.json（fw thesis 维护）与旧 signals jsonl 仍是文件，import_files() 每次 flow 开始时同步进库。
导出：export_csv() 生成人可读的只读 CSV 副本（备份 / 查看用，系统不再读 CSV）。
"""
from __future__ import annotations

import csv
import datetime as dt
import json
import os

from fw import common as C
from fw.store import db

from fw.util.datamul import data_path

THESIS_JSON = data_path("thesis.json")
SIGNALS_DIR = os.path.join(C.ROOT, "data", "report", "signals")

HOLDINGS_COLS = ["名称", "代码", "市场", "持仓数量", "可用数量", "成本价", "币种", "当前定位", "可用基准日"]
ACCOUNT_COLS = ["更新日期", "总资产", "总市值", "可用资金", "浮动盈亏", "仓位"]
OPERATIONS_COLS = ["日期", "时间", "操作", "名称", "代码", "数量", "价格", "备注"]
WATCH_COLS = ["代码", "名称", "行业", "加入日期", "来源", "关注要点"]


# ---------------------------------------------------------------- 基础

def _norm(code_raw):
    from fw.sources._http import normalize
    try:
        n = normalize(code_raw)
        return n["code"], n["market"]
    except Exception:  # noqa: BLE001
        return str(code_raw).strip(), None


def norm_code(code_raw) -> str:
    return _norm(code_raw)[0]


def _kind(market_type, code, market):
    t = str(market_type or "")
    if "QDII" in t:
        return "qdii_etf"
    if "ETF" in t or "LOF" in t:
        return "etf"
    if "港" in t or market == "hk":
        return "hk_stock"
    return "stock"


def _t_plus(market_type, code):
    from fw.sources import ops
    return 0 if ops._is_t0({"type": market_type, "code": code}) else 1


def _lot(code, kind):
    return 200 if str(code).startswith("688") else 100


def _own(conn):
    """(conn, own)：未传连接时新开一个，调用方负责在 own=True 时关闭。"""
    return (conn, False) if conn is not None else (db.connect(), True)


def _upsert_security(conn, code, market, name, market_type, currency, now):
    kind = _kind(market_type, code, market)
    conn.execute(
        "INSERT INTO securities(code, name, market, kind, market_type, currency, lot, t_plus, updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(code) DO UPDATE SET name=excluded.name, market=excluded.market, "
        "kind=excluded.kind, market_type=excluded.market_type, currency=excluded.currency, lot=excluded.lot, "
        "t_plus=excluded.t_plus, updated_at=excluded.updated_at",
        (code, name, market, kind, market_type, currency or "CNY", _lot(code, kind), _t_plus(market_type, code), now))


def _history(conn, code, rec, by, reason):
    conn.execute("INSERT INTO holdings_history(code, snapshot_json, changed_at, changed_by, reason) VALUES (?,?,?,?,?)",
                 (code, C.dumps(rec, None) if rec is not None else None, C.iso(), by, reason))


# ---------------------------------------------------------------- 文件同步（thesis.json、旧 signals jsonl）

def import_thesis(conn, by="import"):
    data = C.load_json(THESIS_JSON, {"items": {}})
    for t in ("premises", "premise_checks", "commodity_links", "risk_contracts"):
        conn.execute(f"DELETE FROM {t}")
    conn.execute("DELETE FROM stances WHERE source='thesis.json'")
    stale_days = data.get("stale_days") or {}
    db.set_meta(conn, "thesis.stale_days", stale_days)
    n = 0
    for code, it in (data.get("items") or {}).items():
        for p in it.get("premises") or []:
            conn.execute("INSERT OR REPLACE INTO premises(code, pid, text, kind, supports, query, status, since, checked, "
                         "evidence, source, ttl_days, archived) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                         (code, p.get("id"), p.get("text") or "", p.get("kind"), p.get("supports"), p.get("query"),
                          p.get("status") or "待核实", p.get("since"), p.get("checked"), p.get("evidence"), p.get("source"),
                          p.get("ttl_days"), 1 if p.get("status") == "已归档" else 0))
            n += 1
        for s in it.get("commodities") or []:
            conn.execute("INSERT OR IGNORE INTO commodity_links(code, series_id) VALUES (?,?)", (code, s))
        if it.get("risk_contract"):
            conn.execute("INSERT OR REPLACE INTO risk_contracts(code, contract_json, updated_at) VALUES (?,?,?)",
                         (code, C.dumps(it["risk_contract"], None), C.iso()))
        for h in it.get("history") or []:
            op = h.get("op")
            if op == "check":
                old = h.get("old")
                old_status = old.get("status") if isinstance(old, dict) else old
                conn.execute("INSERT INTO premise_checks(code, pid, old_status, new_status, evidence, source, checked_at, by) "
                             "VALUES (?,?,?,?,?,?,?,?)",
                             (code, h.get("id"), old_status, h.get("status"), h.get("evidence"),
                              h.get("source"), h.get("at"), h.get("by")))
            elif op in ("apply", "revert", "propose"):
                conn.execute("INSERT INTO stances(code, stance, prev_stance, reason, decided_by, valid_from, status, source) "
                             "VALUES (?,?,?,?,?,?,?, 'thesis.json')",
                             (code, h.get("stance") or "", h.get("from"), h.get("reason"), h.get("by") or "张小凡",
                              h.get("at") or "", {"apply": "applied", "revert": "reverted", "propose": "proposed"}[op]))
    return n


def import_signals(conn, days: int | None = None):
    """旧 data/report/signals/*.jsonl → legacy_signal_events（原样保留）+ triggers（候选作为证据）。"""
    import glob
    files = sorted(glob.glob(os.path.join(SIGNALS_DIR, "*.jsonl")))
    if days:
        files = files[-days:]
    added = 0
    for path in files:
        d = C.norm_date(os.path.basename(path)[:8])
        with open(path, encoding="utf-8") as f:
            for i, line in enumerate(f):
                line = line.strip()
                if not line:
                    continue
                try:
                    ev = json.loads(line)
                except json.JSONDecodeError:
                    continue
                cur = conn.execute("INSERT OR IGNORE INTO legacy_signal_events(trade_date, line_no, event, signal_id, payload) "
                                   "VALUES (?,?,?,?,?)", (d, i, ev.get("event"), ev.get("id"), line))
                added += cur.rowcount
                if ev.get("event") == "candidate" and ev.get("id"):
                    conn.execute("INSERT OR IGNORE INTO triggers(id, trade_date, slot, code, rule, type, direction, price, detail, "
                                 "ev_json, source, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                                 (ev["id"], d, ev.get("time"), ev.get("code"), ev.get("rule"), ev.get("type"), ev.get("side"),
                                  ev.get("price"), ev.get("reason"), C.dumps(ev.get("ev") or ev.get("metrics"), None),
                                  "legacy", ev.get("ts") or C.iso()))
    return added


def import_files(conn=None, by="import", signal_days: int | None = None) -> dict:
    conn, own = _own(conn)
    try:
        with conn:
            res = {"premises": import_thesis(conn, by), "signal_events_added": import_signals(conn, signal_days)}
            db.set_meta(conn, "ledger.last_import", {"at": C.iso(), "by": by, **res})
        return res
    finally:
        if own:
            conn.close()


# ---------------------------------------------------------------- 读取

def holdings_rows(conn=None, derive=True, today=None) -> list[dict]:
    """[{code, market, name, type, shares, available, cost, currency, stance, base_date}]；
    derive=True 时按 T+1 规则把基准日的可用数量推进到今天（见 fw.sources.ops）。"""
    conn, own = _own(conn)
    try:
        rows = []
        for r in db.rows(conn, "SELECT * FROM holdings ORDER BY position, code"):
            rows.append({"code": r["code"], "market": _norm(r["code_raw"] or r["code"])[1], "name": r["name"],
                         "type": r["market_type"], "shares": r["shares"], "available": r["available_base"],
                         "cost": r["cost"], "currency": r["currency"], "stance": r["stance"],
                         "base_date": dt.date.fromisoformat(r["base_date"]) if r["base_date"] else None})
        if not derive:
            return rows
        from fw.sources import ops as O
        ops = [{"code": o["code"], "date": dt.date.fromisoformat(o["trade_date"]), "side": o["side"], "qty": o["qty"],
                "op": o["op_text"], "price": o["price"], "name": o["name"], "raw": o}
               for o in db.rows(conn, "SELECT * FROM operations")]
        try:
            return O.derive_available(rows, ops, O.trading_days(count=60), today)
        except Exception:  # noqa: BLE001
            return rows
    finally:
        if own:
            conn.close()


def account_row(conn=None) -> dict:
    conn, own = _own(conn)
    try:
        r = db.one(conn, "SELECT * FROM account_snapshots ORDER BY as_of_date DESC, id DESC LIMIT 1")
        if not r:
            return {}
        return {"updated": r["as_of_date"], "total_assets": r["total_assets"], "market_value": r["market_value"],
                "cash_available": r["cash"], "float_pnl": r["float_pnl"], "position_ratio": r["position_ratio"],
                "confirmed": bool(r["confirmed"]), "source": r["source"]}
    finally:
        if own:
            conn.close()


def operations_rows(conn=None, trade_date: str | None = None) -> list[dict]:
    """成交流水（按日期、录入顺序升序）；trade_date 为 YYYY-MM-DD 时只取当天。"""
    conn, own = _own(conn)
    try:
        if trade_date:
            return db.rows(conn, "SELECT * FROM operations WHERE trade_date=? ORDER BY trade_time, id", (C.norm_date(trade_date),))
        return db.rows(conn, "SELECT * FROM operations ORDER BY trade_date, trade_time, id")
    finally:
        if own:
            conn.close()


def watchlist_rows(conn=None) -> list[dict]:
    """当前自选股（active=1）→ [{code, name, industry, added, source, focus}]。"""
    conn, own = _own(conn)
    try:
        return [{"code": r["code"], "name": r["name"] or "", "industry": r["industry"] or "", "added": r["added_date"] or "",
                 "source": r["source"] or "", "focus": r["focus"] or ""}
                for r in db.rows(conn, "SELECT * FROM watchlist WHERE active=1 ORDER BY position, code")]
    finally:
        if own:
            conn.close()


# ---------------------------------------------------------------- 对账

def reconcile(conn=None, tol=1e-6) -> dict:
    """按 operations 重放持仓，与 holdings 快照对账。

    holdings 的 shares 是「基准日」快照，所以只能对账：基准日之后的成交是否会让数量变负、
    以及最近两次 holdings 快照之间的数量变化是否能被期间成交解释。差异列出给人确认，不自动修。
    """
    conn, own = _own(conn)
    try:
        issues, checked = [], 0
        hold = {r["code"]: r for r in db.rows(conn, "SELECT * FROM holdings")}
        ops = db.rows(conn, "SELECT * FROM operations ORDER BY trade_date, id")
        for code, h in hold.items():
            checked += 1
            after = [o for o in ops if o["code"] == code and h["base_date"] and o["trade_date"] > h["base_date"]]
            net = sum(o["qty"] if o["side"] == "buy" else -o["qty"] for o in after)
            if h["shares"] + net < -tol:
                issues.append({"code": code, "name": h["name"], "kind": "negative_after_ops",
                               "detail": f"基准日 {h['base_date']} 持仓 {h['shares']:g}，之后净成交 {net:g}，推导为负"})
            if h["available_base"] > h["shares"] + tol:
                issues.append({"code": code, "name": h["name"], "kind": "available_gt_shares",
                               "detail": f"可用 {h['available_base']:g} > 持仓 {h['shares']:g}"})
            hist = db.rows(conn, "SELECT * FROM holdings_history WHERE code=? AND snapshot_json IS NOT NULL ORDER BY id DESC LIMIT 2",
                           (code,))
            if len(hist) == 2:
                new, old = json.loads(hist[0]["snapshot_json"]), json.loads(hist[1]["snapshot_json"])
                if old.get("base_date") and new.get("base_date") and new["base_date"] > old["base_date"]:
                    between = [o for o in ops if o["code"] == code and old["base_date"] < o["trade_date"] <= new["base_date"]]
                    exp = old["shares"] + sum(o["qty"] if o["side"] == "buy" else -o["qty"] for o in between)
                    if abs(exp - new["shares"]) > tol:
                        issues.append({"code": code, "name": h["name"], "kind": "snapshot_mismatch",
                                       "detail": f"{old['base_date']} 持仓 {old['shares']:g} + 期间成交 → {exp:g}，"
                                                 f"但 {new['base_date']} 快照为 {new['shares']:g}"})
        acc = db.one(conn, "SELECT * FROM account_snapshots ORDER BY as_of_date DESC, id DESC LIMIT 1")
        if acc and acc["as_of_date"]:
            age = (dt.date.today() - dt.date.fromisoformat(acc["as_of_date"])).days
            if age > 3:
                issues.append({"code": None, "name": "账户", "kind": "account_stale",
                               "detail": f"最新账户快照 {acc['as_of_date']}，已 {age} 天未更新"})
        return {"checked": checked, "issues": issues, "ok": not [i for i in issues if i["kind"] != "account_stale"]}
    finally:
        if own:
            conn.close()


# ---------------------------------------------------------------- 导出（只读副本）

def export_csv(out_dir: str, conn=None) -> list[str]:
    conn, own = _own(conn)
    os.makedirs(out_dir, exist_ok=True)
    written = []

    def w(name, cols, rows):
        p = os.path.join(out_dir, name)
        with open(p, "w", encoding="utf-8-sig", newline="") as f:
            wr = csv.writer(f)
            wr.writerow(cols)
            wr.writerows(rows)
        written.append(p)

    def g(v):
        if v is None:
            return ""
        if isinstance(v, float) and v.is_integer():
            return str(int(v))
        return str(v)

    try:
        w("holdings.csv", HOLDINGS_COLS, [[r["name"], r["code_raw"] or r["code"], r["market_type"], g(r["shares"]),
                                           g(r["available_base"]), g(r["cost"]), r["currency"], r["stance"] or "",
                                           r["base_date"] or ""]
                                          for r in db.rows(conn, "SELECT * FROM holdings ORDER BY position, code")])
        w("account.csv", ACCOUNT_COLS, [[r["as_of_date"], g(r["total_assets"]), g(r["market_value"]), g(r["cash"]),
                                         g(r["float_pnl"]), r["position_ratio"] or ""]
                                        for r in db.rows(conn, "SELECT * FROM account_snapshots ORDER BY as_of_date, id")])
        w("operations.csv", OPERATIONS_COLS, [[r["trade_date"], r["trade_time"] or "", r["op_text"] or ("买入" if r["side"] == "buy" else "卖出"),
                                               r["name"] or "", r["code_raw"] or r["code"], g(r["qty"]), g(r["price"]), r["note"] or ""]
                                              for r in db.rows(conn, "SELECT * FROM operations ORDER BY trade_date, trade_time, id")])
        w("watchlist.csv", WATCH_COLS, [[r["code_raw"] or r["code"], r["name"], r["industry"], r["added_date"], r["source"], r["focus"]]
                                        for r in db.rows(conn, "SELECT * FROM watchlist WHERE active=1 ORDER BY position, code")])
        return written
    finally:
        if own:
            conn.close()


# ---------------------------------------------------------------- 写入

def add_operation(conn, *, trade_date, side, code, qty, price, trade_time=None, name=None, note=None,
                  advice_id=None, by="manual", check_available=True) -> int:
    """录入一笔成交。check_available=False 用于补录已发生的真实成交（持仓快照尚未更新时不拦截）。"""
    if side not in ("buy", "sell"):
        raise ValueError("side 必须是 buy/sell")
    if not qty or float(qty) <= 0:
        raise ValueError("数量必须为正")
    if price is not None and float(price) <= 0:
        raise ValueError("价格必须为正")
    code_n, _m = _norm(code)
    sec = db.one(conn, "SELECT * FROM securities WHERE code=?", (code_n,))
    if side == "sell" and check_available:
        if not sec:
            raise ValueError(f"未知标的 {code}，卖出前需先有持仓（补录真实成交可加 --force）")
        h = {r["code"]: r for r in holdings_rows(conn)}.get(code_n)
        if not h or (h.get("available") or 0) + 1e-9 < float(qty):
            raise ValueError(f"可卖数量不足：{code_n} 可卖 {(h or {}).get('available')}，卖出 {qty}（补录真实成交可加 --force）")
    cur = conn.execute("INSERT INTO operations(trade_date, trade_time, side, op_text, code, code_raw, name, qty, price, "
                       "advice_id, note, source, created_at, created_by) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                       (C.norm_date(trade_date), trade_time, side, "买入" if side == "buy" else "卖出", code_n, str(code),
                        name or (sec or {}).get("name"), float(qty), float(price) if price is not None else None,
                        advice_id, note, "manual", C.iso(), by))
    if advice_id:
        conn.execute("UPDATE advices SET filled_qty = filled_qty + ? WHERE id=?", (float(qty), advice_id))
    return cur.lastrowid


def add_account_snapshot(conn, *, as_of_date, total_assets, market_value=None, cash=None, float_pnl=None,
                         position_ratio=None, by="manual") -> int:
    if not total_assets or float(total_assets) <= 0:
        raise ValueError("总资产必须为正")
    cur = conn.execute("INSERT INTO account_snapshots(as_of_date, total_assets, market_value, cash, float_pnl, position_ratio, "
                       "source, confirmed, created_at, created_by) VALUES (?,?,?,?,?,?,?,?,?,?)",
                       (C.norm_date(as_of_date), float(total_assets), market_value, cash, float_pnl, position_ratio,
                        "manual", 1, C.iso(), by))
    return cur.lastrowid


_HOLDING_FIELDS = ("name", "market_type", "shares", "available_base", "base_date", "cost", "currency", "stance")


def set_holding(conn, code, *, by="manual", **fields) -> dict:
    """新增或更新一只持仓（按券商快照）。只改传入的字段；新建时 shares 必填，available_base 默认等于 shares。
    fields 取 name / market_type / shares / available_base / base_date / cost / currency / stance。"""
    bad = set(fields) - set(_HOLDING_FIELDS)
    if bad:
        raise ValueError(f"未知字段 {sorted(bad)}")
    code_n, market = _norm(code)
    old = db.one(conn, "SELECT * FROM holdings WHERE code=?", (code_n,))
    if old is None and fields.get("shares") is None:
        raise ValueError(f"{code_n} 还不是持仓：新建需要给出持仓数量")
    rec = {k: (old or {}).get(k) for k in _HOLDING_FIELDS}
    rec.update({k: v for k, v in fields.items() if v is not None})
    rec["shares"] = float(rec["shares"])
    rec["available_base"] = float(rec["available_base"] if rec.get("available_base") is not None else rec["shares"])
    if rec["shares"] < 0 or rec["available_base"] < 0:
        raise ValueError("数量不能为负")
    if rec["available_base"] > rec["shares"] + 1e-9:
        raise ValueError(f"可用 {rec['available_base']:g} 大于持仓 {rec['shares']:g}")
    if rec.get("cost") is not None:
        rec["cost"] = float(rec["cost"])
    rec["base_date"] = C.norm_date(rec["base_date"]) if rec.get("base_date") else None
    rec["currency"] = rec.get("currency") or "CNY"
    if not rec.get("name"):
        sec = db.one(conn, "SELECT name FROM securities WHERE code=?", (code_n,))
        rec["name"] = (sec or {}).get("name")
    now = C.iso()
    _upsert_security(conn, code_n, market, rec["name"], rec["market_type"], rec["currency"], now)
    if old is None:
        pos = (db.one(conn, "SELECT MAX(position) AS m FROM holdings") or {}).get("m")
        conn.execute("INSERT INTO holdings(code, code_raw, name, market_type, shares, available_base, base_date, cost, currency, "
                     "stance, position, updated_at, updated_by) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                     (code_n, str(code).strip(), rec["name"], rec["market_type"], rec["shares"], rec["available_base"],
                      rec["base_date"], rec["cost"], rec["currency"], rec["stance"], (pos if pos is not None else -1) + 1, now, by))
    else:
        conn.execute("UPDATE holdings SET name=?, market_type=?, shares=?, available_base=?, base_date=?, cost=?, currency=?, "
                     "stance=?, updated_at=?, updated_by=? WHERE code=?",
                     (rec["name"], rec["market_type"], rec["shares"], rec["available_base"], rec["base_date"], rec["cost"],
                      rec["currency"], rec["stance"], now, by, code_n))
    _history(conn, code_n, {"code": code_n, **rec}, by, "update" if old else "create")
    return {"code": code_n, **rec}


def remove_holding(conn, code, *, by="manual") -> bool:
    """清仓后移出持仓表（历史留在 holdings_history，成交流水不动）。"""
    code_n = norm_code(code)
    cur = conn.execute("DELETE FROM holdings WHERE code=?", (code_n,))
    if cur.rowcount:
        _history(conn, code_n, None, by, "removed")
    return bool(cur.rowcount)


def set_stance(conn, code, stance, *, by="manual") -> str | None:
    """改持仓的「当前定位」，返回旧定位；不是持仓时抛 KeyError。"""
    code_n = norm_code(code)
    old = db.one(conn, "SELECT * FROM holdings WHERE code=?", (code_n,))
    if old is None:
        raise KeyError(code_n)
    now = C.iso()
    conn.execute("UPDATE holdings SET stance=?, updated_at=?, updated_by=? WHERE code=?", (stance, now, by, code_n))
    _history(conn, code_n, {**{k: old[k] for k in ("code", *_HOLDING_FIELDS)}, "stance": stance}, by, "stance")
    return old["stance"]


def replace_watchlist(conn, rows: list[dict]) -> int:
    """整体替换自选股：rows=[{code,name,industry,added,source,focus}] 置为 active 并按顺序排；
    不在新名单里的旧行置 active=0（保留，可追溯）。"""
    conn.execute("UPDATE watchlist SET active=0")
    for i, r in enumerate(rows):
        raw = str(r["code"]).strip()
        conn.execute("INSERT INTO watchlist(code, code_raw, name, industry, added_date, source, focus, active, position) "
                     "VALUES (?,?,?,?,?,?,?,1,?) ON CONFLICT(code) DO UPDATE SET code_raw=excluded.code_raw, name=excluded.name, "
                     "industry=excluded.industry, added_date=excluded.added_date, source=excluded.source, focus=excluded.focus, "
                     "active=1, position=excluded.position",
                     (norm_code(raw), raw, r.get("name") or "", r.get("industry") or "", r.get("added") or "",
                      r.get("source") or "", " ".join(str(r.get("focus") or "").split()), i))
    return len(rows)


MANUAL_SOURCE = "manual"   # 人手工加入的自选股：周度选股整体替换时保留，只能用 fw store watch rm 移出


def add_watch(conn, code, *, name="", industry="", focus="", by="manual") -> dict:
    """手工加入自选股（来源 manual，排在名单末尾）；已在名单里的改为 manual 并更新给出的字段。"""
    raw = str(code).strip()
    code_n = norm_code(raw)
    old = conn.execute("SELECT * FROM watchlist WHERE code=?", (code_n,)).fetchone()
    pos = conn.execute("SELECT COALESCE(MAX(position), -1) + 1 FROM watchlist WHERE active=1").fetchone()[0]
    added = old["added_date"] if old and old["active"] and old["added_date"] else C.today_str()
    conn.execute("INSERT INTO watchlist(code, code_raw, name, industry, added_date, source, focus, active, position) "
                 "VALUES (?,?,?,?,?,?,?,1,?) ON CONFLICT(code) DO UPDATE SET code_raw=excluded.code_raw, "
                 "name=COALESCE(NULLIF(excluded.name, ''), watchlist.name), industry=COALESCE(NULLIF(excluded.industry, ''), watchlist.industry), "
                 "added_date=excluded.added_date, source=excluded.source, focus=COALESCE(NULLIF(excluded.focus, ''), watchlist.focus), "
                 "position=CASE WHEN watchlist.active=1 THEN watchlist.position ELSE excluded.position END, active=1",
                 (code_n, raw, name or "", industry or "", added, MANUAL_SOURCE, " ".join(str(focus or "").split()), pos))
    return next(w for w in watchlist_rows(conn) if w["code"] == code_n)


def remove_watch(conn, code, *, by="manual") -> bool:
    """移出自选股（置 active=0，行保留可追溯）。"""
    return conn.execute("UPDATE watchlist SET active=0 WHERE code=? AND active=1", (norm_code(code),)).rowcount > 0
