"""L1 采集：调用 fw.sources 的接口 → 规范化 → schema 校验 → 落盘 data/daily/<日>/。

只取数、不做判断。接口函数原样复用（限速、熔断、回退都在 _http.py 里）。

四个盘前 collector 可以并行（Prefect 里用全局并发 net=1 串行联网）：
  collect_overnight  指数/开市状态、商品、快讯与政策快讯、ETF 份额
  sync_archives      持仓 + 自选的公告档案增量同步、资料档案刷新
  collect_main       账户、持仓逐只（行情/技术位/近 5 日资金/两融/新闻/前提）、自选、ETF 溢价、
                     南向、板块资金、宽基脉搏、大盘资金面
  collect_intraday   盘中时点快照（沿用 snapshot(mode=intraday)）

assemble_snapshot() 把数据包重新拼成旧 snapshot 结构，给 L2 计算里复用的旧引擎
（signals_engine / core_value / portfolio_risk）读取，保证新旧口径一致。

影子期隔离：公告/资料档案写 data/shadow/archive/（首次从线上目录复制），
不写 cache/snapshot_*.json，避免改变线上 MiniMax 任务看到的「新增公告」与快照。
"""
from __future__ import annotations

import datetime as dt
import os
import shutil
import time
from concurrent.futures import ThreadPoolExecutor

from fw import common as C
from fw.daily import DailyPack


# ---------------------------------------------------------------- 环境

def _errs():
    return []


def _safe(errors, label, fn, *a, **kw):
    t0 = time.time()
    try:
        return fn(*a, **kw)
    except Exception as e:  # noqa: BLE001
        errors.append({"item": label, "error": f"{type(e).__name__}: {e}"[:300]})
        return None
    finally:
        dt_ = time.time() - t0
        if dt_ > 5:
            _log().info("STAGE collect.%s %.1fs", label, dt_)


def _log():
    try:
        from fw.util import logroll
        return logroll.logger("fw.collect")
    except Exception:  # noqa: BLE001
        import logging
        return logging.getLogger("fw.collect")


def archive_dirs() -> dict:
    """影子期把公告/资料档案重定向到独立目录（首次从线上目录复制一份作为起点）。"""
    from fw.sources import archive
    if not C.is_shadow():
        return {"announcements": archive.ANN_DIR, "profiles": archive.PROFILE_DIR}
    base = os.path.join(C.abspath(C.system_config()["shadow_dir"]), "archive")
    live = getattr(archive, "_FW_LIVE_DIRS", None) or {"announcements": archive.ANN_DIR, "profiles": archive.PROFILE_DIR}
    archive._FW_LIVE_DIRS = live
    out = {}
    for key in ("announcements", "profiles"):
        d = os.path.join(base, key)
        if not os.path.isdir(d):
            if os.path.isdir(live[key]):
                shutil.copytree(live[key], d)
            else:
                os.makedirs(d, exist_ok=True)
        out[key] = d
    archive.ANN_DIR, archive.PROFILE_DIR = out["announcements"], out["profiles"]
    return out


def _holdings_and_watch():
    from fw.store import ledger
    from fw.sources import watchlist as wl
    hs = ledger.holdings_rows(derive=True)
    held = {h["code"] for h in hs}
    watch = [w for w in (wl.watchlist() or []) if w["code"] not in held]
    return hs, watch


def _jsonable(o):
    if isinstance(o, dict):
        return {k: _jsonable(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_jsonable(v) for v in o]
    if isinstance(o, (dt.date, dt.datetime)):
        return o.isoformat()
    if isinstance(o, set):
        return sorted(o)
    return o


def _kind(h):
    t = str(h.get("type") or "")
    if "QDII" in t:
        return "qdii_etf"
    if "ETF" in t or "LOF" in t:
        return "etf"
    if h.get("market") == "hk" or "港" in t:
        return "hk_stock"
    return "stock"


# ---------------------------------------------------------------- 盘前：隔夜

def collect_overnight(trade_date, job_run_id=None) -> dict:
    from fw.sources import commodity, market_pulse, news, quotes, thesis as th
    pack = DailyPack(trade_date, job_run_id)
    errors = []
    ms = _safe(errors, "market_status", quotes.market_status)
    idx = _safe(errors, "index_quotes", quotes.index_quotes) or []
    pack.write_json("market/indices.json", "indices", _jsonable({"market_status": ms, "indices": idx}),
                    name="indices", as_of=(ms or {}).get("now"), sources=["tencent"], errors=errors)

    # 商品：持仓前提关联的品种
    e2 = []
    hs, _w = _holdings_and_watch()
    ths = _safe(e2, "thesis", th.summaries, [h["code"] for h in hs]) or {}
    cids = sorted({i for t in ths.values() for i in (t or {}).get("commodities") or []})
    rows = (_safe(e2, "commodity", commodity.prices, cids) or []) if cids else []
    e2 += [{"item": f"commodity {r['id']}", "error": r["error"]} for r in rows if r.get("error")]
    pack.write_json("commodity.json", "commodity", _jsonable({"series": rows}), name="commodity",
                    sources=["ctia", "sina", "eastmoney"], errors=e2)

    # 快讯：上一交易日 15:00 以来
    e3 = []
    since = _news_since(ms)
    flash = _safe(e3, "flash_news", news.flash_news, 30) or []
    policy = _safe(e3, "policy_news", news.policy_news, since, 25) or []
    pack.write_json("news/news.json", "news", _jsonable({"since": since, "flash": flash, "policy": policy}),
                    name="news", sources=["sina"], errors=e3)
    pack.write_md("news/flash.md", _news_md("7x24 快讯", flash), front={"source": "sina 7x24", "count": len(flash),
                                                                        "since": since}, name="news/flash")
    pack.write_md("news/policy.md", _news_md("政策 / 国家队快讯", policy), front={"source": "sina 7x24", "count": len(policy),
                                                                             "since": since}, name="news/policy")

    # ETF 份额（上交所前一晚发布）
    e4 = []
    sh = _safe(e4, "etf_shares", market_pulse.etf_shares)
    if sh and sh.get("errors"):
        e4 += [{"item": "etf_shares", "error": str(x)} for x in sh["errors"]]
    pack.write_json("market/etf_shares.json", "pulse", _jsonable({"pulse": None, "shares": sh}), name="etf_shares",
                    sources=["sse"], errors=e4)
    return {"errors": len(errors) + len(e2) + len(e3) + len(e4), "indices": len(idx), "commodity": len(rows),
            "flash": len(flash), "policy": len(policy)}


def _news_since(ms):
    now = C.now().replace(tzinfo=None)
    d = (ms or {}).get("a_last_quote_date") or ""
    if len(d) == 8 and d != now.strftime("%Y%m%d"):
        return f"{d[:4]}-{d[4:6]}-{d[6:]} 15:00:00"
    return (now - dt.timedelta(hours=18)).strftime("%Y-%m-%d %H:%M:%S")


def _news_md(title, items):
    lines = [f"# {title}", ""]
    for it in items or []:
        if isinstance(it, str):
            lines.append(f"- {it}")
        else:
            lines.append(f"- {it.get('time') or it.get('date') or ''} {str(it.get('text') or it.get('content') or it.get('title') or '').strip()}")
    if len(lines) == 2:
        lines.append("- 无")
    return "\n".join(lines)


# ---------------------------------------------------------------- 盘前：档案

def sync_archives(trade_date, job_run_id=None) -> dict:
    from fw.sources import archive
    dirs = archive_dirs()
    pack = DailyPack(trade_date, job_run_id)
    errors = []
    hs, watch = _holdings_and_watch()
    hcodes, wcodes = [h["code"] for h in hs], [w["code"] for w in watch]
    ann = (_safe(errors, "sync_announcements", archive.sync_announcements, hcodes, 3) or []) + \
          (_safe(errors, "sync_announcements(watch)", archive.sync_announcements, wcodes, 3) or [] if wcodes else [])
    errors += [{"item": f"announcements {r['code']}", "error": f"{r.get('error')}（已用本地档案）"} for r in ann if r.get("status") == "error"]
    prof = (_safe(errors, "sync_profiles", archive.sync_profiles, hcodes) or []) + \
           (_safe(errors, "sync_profiles(watch)", archive.sync_profiles, wcodes, False, 7) or [] if wcodes else [])
    errors += [{"item": f"profile {r['code']}", "error": r.get("error")} for r in prof if r.get("status") == "error"]
    data = {"archive_dir": C.relpath(dirs["announcements"]), "profile_dir": C.relpath(dirs["profiles"]),
            "announcements": [{"code": r["code"], "status": r.get("status", "?"), "new": r.get("new") or [],
                               "today": r.get("today") or [], "error": r.get("error")} for r in ann],
            "profiles": prof}
    pack.write_json("archives.json", "archives", _jsonable(data), name="archives",
                    sources=["cninfo", "hkex", "eastmoney"], errors=errors)
    return {"errors": len(errors), "announcements_new": sum(len(r.get("new") or []) for r in ann),
            "profiles_updated": sum(r.get("status") == "updated" for r in prof)}


# ---------------------------------------------------------------- 盘前：主数据

def collect_main(trade_date, job_run_id=None) -> dict:
    from fw.sources import capital, fund, market_flow, market_pulse, news, quotes, thesis as th
    from fw.sources import watchlist as wl
    from fw.sources.holdings import merge_position
    from fw.store import ledger
    archive_dirs()
    pack = DailyPack(trade_date, job_run_id)

    # 账户
    acc = ledger.account_row()
    age = None
    if acc.get("updated"):
        try:
            age = (dt.date.fromisoformat(C.norm_date(acc["updated"])) - dt.date.fromisoformat(pack.trade_date)).days * -1
        except ValueError:
            age = None
    acc_err = [] if acc else [{"item": "account", "error": "台账没有账户快照"}]
    pack.write_json("account.json", "account", _jsonable({"account": {k: acc.get(k) for k in (
        "updated", "total_assets", "market_value", "cash_available", "float_pnl", "position_ratio")},
        "ledger_source": ledger.ledger_source(), "age_days": age}),
        name="account", as_of=acc.get("updated"), sources=[ledger.ledger_source()], errors=acc_err,
        status="failed" if not acc.get("total_assets") else None)

    hs, watch = _holdings_and_watch()
    codes = [h["code"] for h in hs]
    by = {h["code"]: h for h in hs}
    errors = []
    qs = _safe(errors, "realtime_quotes", quotes.realtime_quotes, codes) or []
    qmap = {q["code"]: q for q in qs}
    ths = _safe(errors, "thesis", th.summaries, codes) or {}
    cms = {r["id"]: r for r in (pack.read("commodity.json") or {}).get("series") or []}

    def per(h):
        c, e = h["code"], []
        item = {"tech": _safe(e, f"tech_levels {c}", quotes.tech_levels, c),
                "fund_flow_5d": _safe(e, f"fund_flow_daily {c}", capital.fund_flow_daily, c, 5),
                "margin_3d": _safe(e, f"margin {c}", capital.margin, c, 3) if h.get("market") != "hk" else None,
                "news": _safe(e, f"stock_news {c}", news.stock_news, h.get("name") or c, 5)}
        return c, item, e

    with ThreadPoolExecutor(max_workers=6) as ex:
        details = list(ex.map(per, hs))
    sec_written, sec_failed = 0, []
    for c, item, e in details:
        h = by[c]
        q = qmap.get(c)
        t = ths.get(c) or {}
        hold = {k: h.get(k) for k in ("name", "shares", "available", "cost", "currency", "stance", "type",
                                      "locked_today", "available_derived", "base_available", "base_date")}
        data = {"code": c, "name": h.get("name"), "market": h.get("market"), "kind": _kind(h), "held": True,
                "is_watch": False, "quote": q, "holding": hold, **item,
                "thesis": t or None,
                "commodity": [cms[i] for i in (t.get("commodities") or []) if i in cms] or None}
        if not q:
            e.append({"item": f"realtime_quotes {c}", "error": "无报价"})
        try:
            pack.write_json(f"securities/{c}.json", "security_daily", _jsonable(data), name=f"securities/{c}",
                            as_of=(q or {}).get("quote_time"), sources=["tencent", "eastmoney"], errors=e,
                            critical=True, status="failed" if not q else None)
            sec_written += 1
        except Exception as ex_:  # noqa: BLE001
            sec_failed.append(c)
            pack.mark(f"securities/{c}", "failed", note=str(ex_)[:300], critical=True)
        errors += e
    pack.write_json("securities_index.json", "watchlist", {"rows": [{"code": h["code"], "name": h.get("name"),
                                                                     "price": (qmap.get(h["code"]) or {}).get("price")}
                                                                    for h in hs]},
                    name="securities", sources=["ledger"], critical=True,
                    status="failed" if sec_failed or not hs else None, errors=[{"item": c, "error": "落盘失败"} for c in sec_failed])

    # 自选
    ew = []
    rows, errs = ([], [])
    if watch:
        rows, errs = _safe(ew, "watch_rows", wl.watch_rows, watch) or ([], [])
    ew += [{"item": "watch", "error": str(x)} for x in errs or []]
    pack.write_json("watchlist.json", "watchlist", _jsonable({"rows": rows}), name="watchlist", sources=["tencent"], errors=ew)

    # 市场
    em = []
    pack.write_json("market/etf_premium.json", "etf_premium",
                    _jsonable({"rows": _safe(em, "etf_premium", fund.etf_premium, codes)}), name="etf_premium",
                    sources=["tencent"], errors=em)
    ec = []
    pack.write_json("market/connect_flow.json", "connect_flow",
                    _jsonable({"connect": _safe(ec, "connect_flow", capital.connect_flow)}), name="connect_flow",
                    sources=["eastmoney"], errors=ec)
    es = []
    from fw.sources import sector_flow as SF
    flows = _safe(es, "sector_flows", SF.summary)
    es += [{"item": "sector_flows", "error": str(x)} for x in (flows or {}).get("errors") or []]
    pack.write_json("market/sector_flow.json", "sector_flow", _jsonable({
        "inflow": _safe(es, "sector_flow_in", capital.sector_flow, "industry", 5),
        "outflow": _safe(es, "sector_flow_out", capital.sector_flow, "industry", 5, True),
        "flows": flows}),
        name="sector_flow", sources=["eastmoney", "sina"], errors=es)
    ep = []
    pulse = _safe(ep, "market_pulse", market_pulse.pulse)
    ep += [{"item": "market_pulse", "error": str(x)} for x in (pulse or {}).get("errors") or []]
    shares = (pack.read("market/etf_shares.json") or {}).get("shares")
    pack.write_json("market/pulse.json", "pulse", _jsonable({"pulse": pulse, "shares": shares}), name="pulse",
                    sources=["tencent", "sse"], errors=ep)
    eb = []
    mf = _safe(eb, "market_flow", market_flow.collect, True) or {}
    eb += [{"item": "market_flow", "error": str(x)} for x in mf.get("errors") or []]
    pack.write_json("market/breadth.json", "breadth", _jsonable(mf), name="breadth",
                    sources=["sina", "eastmoney", "tencent"], errors=eb)
    from fw.sources import batch
    ei = []
    iw = _safe(ei, "index_window", batch.index_window, 60) or {}
    ei += [{"item": f"index_window {k}", "error": v} for k, v in (iw.get("errors") or {}).items()]
    pack.write_json("market/index_window.json", "index_window", _jsonable({"indices": iw.get("indices") or []}),
                    name="index_window", sources=["tencent", "eastmoney"], errors=ei, critical=False)
    # 个股新闻摘要 MD
    for c, item, _e in details:
        ns = item.get("news") or []
        body = "\n".join(f"- {n.get('time') or n.get('date') or ''} [{n.get('title')}]({n.get('url') or ''}) "
                         f"{n.get('media') or ''}：{str(n.get('summary') or n.get('content') or '')[:160]}" for n in ns) or "- 无"
        pack.write_md(f"news/stocks/{c}.md", f"# {by[c].get('name')}（{c}）个股新闻\n\n{body}",
                      front={"code": c, "source": "eastmoney", "count": len(ns)}, register=False)
    return {"securities": sec_written, "failed": sec_failed, "watch": len(rows), "errors": len(errors) + len(ew) + len(em) + len(ec) + len(es) + len(ep) + len(eb),
            "account_age_days": age}


# ---------------------------------------------------------------- 盘中快照

def collect_intraday(trade_date, slot, job_run_id=None) -> dict:
    """盘中时点：复用 snapshot(mode=intraday)；影子期不写线上 cache/snapshot_*.json。"""
    from fw.sources import snapshot as S
    archive_dirs()
    pack = DailyPack(trade_date, job_run_id)
    saved = S._cache
    if C.is_shadow():
        S._cache = lambda out, mode: None
    try:
        snap = S.snapshot("intraday")
    finally:
        S._cache = saved
    snap["slot"] = slot
    rel = f"intraday/{slot.replace(':', '')}.json"
    pack.write_json(rel, "intraday_snapshot", _jsonable(snap), name=f"intraday/{slot.replace(':', '')}",
                    as_of=(snap.get("market") or {}).get("now"), sources=["tencent", "eastmoney"],
                    errors=snap.get("errors") or [], critical=False)
    return {"path": rel, "positions": len(snap.get("positions") or []), "errors": len(snap.get("errors") or [])}


def intraday_snapshot(trade_date, slot) -> dict | None:
    return DailyPack(trade_date).read(f"intraday/{slot.replace(':', '')}.json")


# ---------------------------------------------------------------- 拼回旧 snapshot 结构

def assemble_snapshot(trade_date) -> dict:
    """data/daily/<日>/ → 旧 snapshot(mode=premarket) 结构（供 signals_engine / core_value 等复用）。"""
    from fw.sources.holdings import merge_position
    pack = DailyPack(trade_date)
    idx = pack.read("market/indices.json") or {}
    acc = (pack.read("account.json") or {}).get("account") or {}
    arch = {r["code"]: r for r in (pack.read("archives.json") or {}).get("announcements") or []}
    positions = []
    for row in (pack.read("securities_index.json") or {}).get("rows") or []:
        s = pack.read(f"securities/{row['code']}.json")
        if not s or not s.get("quote"):
            continue
        h = dict(s.get("holding") or {})
        if h.get("base_date"):
            try:
                h["base_date"] = dt.date.fromisoformat(h["base_date"])
            except (TypeError, ValueError):
                pass
        p = merge_position(s["quote"], h)
        if isinstance(p.get("base_date"), dt.date):
            p["base_date"] = p["base_date"].isoformat()
        for k in ("tech", "fund_flow_5d", "margin_3d", "news", "thesis", "commodity", "fund_flow_today"):
            if s.get(k) is not None:
                p[k] = s[k]
        a = arch.get(s["code"]) or {}
        p["announcements_new"] = a.get("new") or []
        p["announcements_3d"] = _recent_ann(s["code"], 3)
        positions.append(p)
    pulse = pack.read("market/pulse.json") or {}
    mp = dict(pulse.get("pulse") or {}) if pulse.get("pulse") else None
    if pulse.get("shares"):
        mp = mp or {}
        mp["shares"] = pulse["shares"]
    news = pack.read("news/news.json") or {}
    sf = pack.read("market/sector_flow.json") or {}
    errs = []
    for name, ent in pack.manifest()["datasets"].items():
        if ent.get("status") in ("failed", "missing"):
            errs.append(f"{name}: {ent.get('note') or ent.get('status')}")
    env_errs = []
    for rel in ("market/indices.json", "account.json", "market/breadth.json", "market/pulse.json"):
        e = pack.read(rel, envelope=True) or {}
        env_errs += [f"{x['item']}: {x['error']}" for x in e.get("errors") or []]
    return {"mode": "premarket", "market": idx.get("market_status"), "account": acc, "indices": idx.get("indices"),
            "positions": positions, "watchlist": (pack.read("watchlist.json") or {}).get("rows") or [],
            "etf_premium": (pack.read("market/etf_premium.json") or {}).get("rows"),
            "connect_flow": (pack.read("market/connect_flow.json") or {}).get("connect"),
            "sector_flow_in": sf.get("inflow"), "sector_flow_out": sf.get("outflow"), "sector_flows": sf.get("flows"),
            "flash_news": news.get("flash"), "policy_news": news.get("policy"),
            "market_pulse": mp, "market_flow": pack.read("market/breadth.json"),
            "errors": errs + env_errs, "generated_at": pack.manifest().get("updated_at"),
            "_trade_date": pack.trade_date}


def _recent_ann(code, days):
    from fw.sources import archive
    archive_dirs()
    try:
        return archive.read_announcements(code, days)
    except Exception:  # noqa: BLE001
        return []
