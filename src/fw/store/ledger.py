"""台账：CSV / thesis.json / signals jsonl → SQLite 导入、对账、导出，以及统一读取入口。

影子期（system.json ledger_source=csv）：人工继续维护 CSV 与 thesis.json，
  import_all() 每次 flow 开始时把它们同步进 fw.db（幂等：台账表整表替换，流水按内容去重）。
切换后（ledger_source=sqlite）：fw.db 是唯一真源，CSV 只由 export_csv() 生成只读副本。

读取统一走 holdings_rows() / account_row() / watch_rows()，返回与 datasources.holdings
相同的结构（中文列名已转英文键），上层不用关心真源在哪。
"""
from __future__ import annotations

import csv
import datetime as dt
import json
import os

from fw import common as C
from fw.store import db

from fw.util.datamul import data_path

HOLDINGS_CSV = data_path("holdings.csv")
ACCOUNT_CSV = data_path("account.csv")
OPERATIONS_CSV = data_path("operations.csv")
WATCHLIST_CSV = data_path("watchlist.csv")
THESIS_JSON = data_path("thesis.json")
SIGNALS_DIR = os.path.join(C.ROOT, "data", "report", "signals")

HOLDINGS_COLS = ["名称", "代码", "市场", "持仓数量", "可用数量", "成本价", "币种", "当前定位", "可用基准日"]
ACCOUNT_COLS = ["更新日期", "总资产", "总市值", "可用资金", "浮动盈亏", "仓位"]
OPERATIONS_COLS = ["日期", "时间", "操作", "名称", "代码", "数量", "价格", "备注"]
WATCH_COLS = ["代码", "名称", "行业", "加入日期", "来源", "关注要点"]


# ---------------------------------------------------------------- 基础

def _read_csv(path):
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8-sig", newline="") as f:
        return [r for r in csv.DictReader(f)]


def _norm(code_raw):
    from fw.sources._http import normalize
    try:
        n = normalize(code_raw)
        return n["code"], n["market"]
    except Exception:  # noqa: BLE001
        return str(code_raw).strip(), None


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


def ledger_source() -> str:
    return C.system_config().get("ledger_source", "csv")


# ---------------------------------------------------------------- 导入

def import_holdings(conn, by="import"):
    rows = _read_csv(HOLDINGS_CSV)
    now = C.iso()
    old = {r["code"]: r for r in db.rows(conn, "SELECT * FROM holdings")}
    conn.execute("DELETE FROM holdings")
    n = 0
    for i, r in enumerate(rows):
        raw = (r.get("代码") or "").strip()
        if not raw:
            continue
        code, market = _norm(raw)
        mt = r.get("市场")
        kind = _kind(mt, code, market)
        conn.execute(
            "INSERT INTO securities(code, name, market, kind, market_type, currency, lot, t_plus, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(code) DO UPDATE SET name=excluded.name, market=excluded.market, "
            "kind=excluded.kind, market_type=excluded.market_type, currency=excluded.currency, lot=excluded.lot, "
            "t_plus=excluded.t_plus, updated_at=excluded.updated_at",
            (code, r.get("名称"), market, kind, mt, r.get("币种") or "CNY", _lot(code, kind), _t_plus(mt, code), now))
        rec = dict(code=code, code_raw=raw, name=r.get("名称"), market_type=mt,
                   shares=C.to_float(r.get("持仓数量")) or 0, available_base=C.to_float(r.get("可用数量")) or 0,
                   base_date=C.norm_date(r["可用基准日"]) if (r.get("可用基准日") or "").strip() else None,
                   cost=C.to_float(r.get("成本价")), currency=r.get("币种") or "CNY", stance=r.get("当前定位"),
                   position=i, updated_at=now, updated_by=by)
        conn.execute(f"INSERT INTO holdings({','.join(rec)}) VALUES ({','.join('?' * len(rec))})", tuple(rec.values()))
        prev = old.get(code)
        changed = not prev or any(str(prev.get(k)) != str(rec[k]) for k in
                                  ("shares", "available_base", "base_date", "cost", "stance"))
        if changed:
            conn.execute("INSERT INTO holdings_history(code, snapshot_json, changed_at, changed_by, reason) VALUES (?,?,?,?,?)",
                         (code, C.dumps(rec, None), now, by, "csv_sync" if prev else "csv_import"))
        n += 1
    for code in set(old) - {(_norm(r.get("代码"))[0]) for r in rows if (r.get("代码") or "").strip()}:
        conn.execute("INSERT INTO holdings_history(code, snapshot_json, changed_at, changed_by, reason) VALUES (?,?,?,?,?)",
                     (code, None, now, by, "removed"))
    return n


def import_account(conn, by="import"):
    rows = _read_csv(ACCOUNT_CSV)
    conn.execute("DELETE FROM account_snapshots WHERE source='csv'")
    n = 0
    for r in rows:
        d = (r.get("更新日期") or "").strip()
        if not d:
            continue
        conn.execute("INSERT INTO account_snapshots(as_of_date, total_assets, market_value, cash, float_pnl, position_ratio, "
                     "source, confirmed, created_at, created_by) VALUES (?,?,?,?,?,?,?,?,?,?)",
                     (C.norm_date(d), C.to_float(r.get("总资产")), C.to_float(r.get("总市值")), C.to_float(r.get("可用资金")),
                      C.to_float(r.get("浮动盈亏")), r.get("仓位"), "csv", 1, C.iso(), by))
        n += 1
    return n


def _op_key(o):
    return (o["trade_date"], o.get("trade_time") or "", o["side"], o["code"], float(o["qty"]),
            round(float(o.get("price") or 0), 4), o.get("note") or "")


def import_operations(conn, by="import"):
    """按内容做多重集合同步：CSV 里某内容出现 k 次、库里已有 m 次，则补插 k-m 行（同价同量成交两次也能保留）。
    库里有而 CSV 已没有的行（人工更正过的旧行）不删，作为 stale 返回，由对账报告列出。"""
    from collections import Counter
    from fw.sources import ops as O
    have = Counter(_op_key(o) for o in db.rows(conn, "SELECT * FROM operations WHERE source='csv'"))
    want, added = Counter(), 0
    for r in _read_csv(OPERATIONS_CSV):
        code = O._norm_code(r.get("代码"))
        d = O._parse_date(r.get("日期"))
        qty = C.to_float(r.get("数量")) or 0
        if not code or not d or qty <= 0:
            continue
        o = dict(trade_date=d.isoformat(), trade_time=(r.get("时间") or "").strip() or None,
                 side="buy" if O._is_buy(r.get("操作")) else "sell", op_text=(r.get("操作") or "").strip(),
                 code=code, code_raw=(r.get("代码") or "").strip(), name=(r.get("名称") or "").strip(),
                 qty=qty, price=C.to_float(r.get("价格")), note=(r.get("备注") or "").strip() or None)
        k = _op_key(o)
        want[k] += 1
        if want[k] <= have[k]:
            continue
        o.update(source="csv", created_at=C.iso(), created_by=by)
        conn.execute(f"INSERT INTO operations({','.join(o)}) VALUES ({','.join('?' * len(o))})", tuple(o.values()))
        added += 1
    stale = [o for o in db.rows(conn, "SELECT * FROM operations WHERE source='csv'") if _op_key(o) not in want]
    return added, stale


def import_watchlist(conn, by="import"):
    conn.execute("DELETE FROM watchlist")
    n = 0
    for i, r in enumerate(_read_csv(WATCHLIST_CSV)):
        raw = (r.get("代码") or "").strip()
        if not raw:
            continue
        code, _m = _norm(raw)
        conn.execute("INSERT OR REPLACE INTO watchlist(code, code_raw, name, industry, added_date, source, focus, active, position) "
                     "VALUES (?,?,?,?,?,?,?,1,?)",
                     (code, raw, r.get("名称"), r.get("行业"), r.get("加入日期"), r.get("来源"), r.get("关注要点"), i))
        n += 1
    return n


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


def import_all(conn=None, by="import", signal_days: int | None = None) -> dict:
    own = conn is None
    conn = conn or db.connect()
    try:
        with conn:
            res = {"holdings": import_holdings(conn, by), "account": import_account(conn, by),
                   "watchlist": import_watchlist(conn, by), "premises": import_thesis(conn, by)}
            added, stale = import_operations(conn, by)
            res["operations_added"] = added
            res["operations_not_in_csv"] = len(stale)
            res["signal_events_added"] = import_signals(conn, signal_days)
            db.set_meta(conn, "ledger.last_import", {"at": C.iso(), "by": by, **res})
        return res
    finally:
        if own:
            conn.close()


# ---------------------------------------------------------------- 读取（与 datasources.holdings 同结构）

def holdings_rows(conn=None, derive=True, today=None) -> list[dict]:
    if ledger_source() != "sqlite":
        import os as _os
        from fw.sources.holdings import holdings
        _os.environ["FW_LEDGER_FORCE_CSV"] = "1"   # 防止 datasources.holdings 的钩子反过来调用本函数
        try:
            return holdings(derive=derive)
        finally:
            _os.environ.pop("FW_LEDGER_FORCE_CSV", None)
    own = conn is None
    conn = conn or db.connect()
    try:
        rows = []
        for r in db.rows(conn, "SELECT * FROM holdings ORDER BY position"):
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
    if ledger_source() != "sqlite":
        from fw.sources.holdings import ACCOUNT_CSV, _read_csv
        from fw.sources._http import to_float
        rows = _read_csv(ACCOUNT_CSV)
        if not rows:
            return {}
        r = rows[-1]
        return {"updated": r.get("更新日期"), "total_assets": to_float(r.get("总资产")), "market_value": to_float(r.get("总市值")),
                "cash_available": to_float(r.get("可用资金")), "float_pnl": to_float(r.get("浮动盈亏")),
                "position_ratio": r.get("仓位")}
    own = conn is None
    conn = conn or db.connect()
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


# ---------------------------------------------------------------- 对账

def reconcile(conn=None, tol=1e-6) -> dict:
    """按 operations 重放持仓，与 holdings 快照对账。

    holdings 的 shares 是「基准日」快照，所以只能对账：基准日之后的成交是否会让数量变负、
    以及最近两次 holdings 快照之间的数量变化是否能被期间成交解释。差异列出给人确认，不自动修。
    """
    own = conn is None
    conn = conn or db.connect()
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
        for o in ops:
            if o["side"] == "sell" and o["code"] not in hold:
                pass  # 已清仓标的的卖出属于正常情况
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


# ---------------------------------------------------------------- 导出（只读副本，不覆盖原 CSV）

def export_csv(out_dir: str, conn=None) -> list[str]:
    own = conn is None
    conn = conn or db.connect()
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
                                          for r in db.rows(conn, "SELECT * FROM holdings ORDER BY position")])
        w("account.csv", ACCOUNT_COLS, [[r["as_of_date"], g(r["total_assets"]), g(r["market_value"]), g(r["cash"]),
                                         g(r["float_pnl"]), r["position_ratio"] or ""]
                                        for r in db.rows(conn, "SELECT * FROM account_snapshots ORDER BY as_of_date, id")])
        w("operations.csv", OPERATIONS_COLS, [[r["trade_date"], r["trade_time"] or "", r["op_text"] or ("买入" if r["side"] == "buy" else "卖出"),
                                               r["name"] or "", r["code_raw"] or r["code"], g(r["qty"]), g(r["price"]), r["note"] or ""]
                                              for r in db.rows(conn, "SELECT * FROM operations ORDER BY trade_date, id")])
        w("watchlist.csv", WATCH_COLS, [[r["code_raw"] or r["code"], r["name"], r["industry"], r["added_date"], r["source"], r["focus"]]
                                        for r in db.rows(conn, "SELECT * FROM watchlist WHERE active=1 ORDER BY position")])
        return written
    finally:
        if own:
            conn.close()


# ---------------------------------------------------------------- 人工写入（fw-web / 命令行；切换后使用）

def add_operation(conn, *, trade_date, side, code, qty, price, trade_time=None, name=None, note=None,
                  advice_id=None, by="manual") -> int:
    if side not in ("buy", "sell"):
        raise ValueError("side 必须是 buy/sell")
    if not qty or float(qty) <= 0:
        raise ValueError("数量必须为正")
    if price is not None and float(price) <= 0:
        raise ValueError("价格必须为正")
    code_n, _m = _norm(code)
    sec = db.one(conn, "SELECT * FROM securities WHERE code=?", (code_n,))
    if not sec and side == "sell":
        raise ValueError(f"未知标的 {code}，卖出前需先有持仓")
    if side == "sell":
        hold = {r["code"]: r for r in holdings_rows(conn)}
        h = hold.get(code_n)
        if not h or (h.get("available") or 0) + 1e-9 < float(qty):
            raise ValueError(f"可卖数量不足：{code_n} 可卖 {(h or {}).get('available')}，卖出 {qty}")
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
