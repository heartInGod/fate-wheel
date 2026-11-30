"""周度选股的计算层（watchlist_selection_design.md 第 2、3 节）：候选池 → 选股信号卡 → 信息压缩。不做选股决策。

build_universe()   全市场 → screen_base（规模 / 可得性）→ 加自定义池 → 排除持仓 → select/universe.json
compute_signals()  批量日 K（截至业务日期，约 6 个月）→ 日 K 相关过滤（上市天数、近 20 日涨幅）
                   → 四类选股线索（fw.selection_themes：强势行业优质股 / 超跌优质股 / 新情绪 / 新政策利好；
                     only_themed 时一类都不命中的不进初筛）→ 每只候选的 select.* 信号卡
drill()            模型初筛选中的标的才取资金流 / 两融 / 公告 / 资料（选股初筛由模型决定，系统不按分数截断）
数据写进业务日期（上一交易日）的数据包 data/daily/<交易日>/select/。
"""
from __future__ import annotations

import os
import statistics

from fw import common as C
from fw import selection_themes as TH
from fw.daily import DailyPack
from fw.signals import compress as CP
from fw.signals import lenses as LZ
from fw.signals import registry as RG

CFG_PATH = os.path.join(C.ROOT, "signals", "universe.json")
NOT_DRILLED = "未下钻（初筛选中后才取数）"


def cfg() -> dict:
    return C.load_json(CFG_PATH, {}) or {}


def _f(v):
    return C.to_float(v)


# ================================================================ 候选池

def build_universe(trade_date, job_run_id=None, codes=None) -> dict:
    """codes：只用给定代码（回放 / 测试）；否则全市场。返回 universe 文档（同时落盘）。"""
    from fw.sources import universe as U
    from fw.store import ledger
    c = cfg()
    pack = DailyPack(trade_date, job_run_id)
    uni = U.all_a_shares(as_of=C.today_str())
    rows = uni["rows"]
    if codes:
        want = {str(x) for x in codes}
        rows = [r for r in rows if r["code"] in want]
    sc = U.screen_base(rows, c.get("screen") or {})
    cands = {r["code"]: r for r in sc["candidates"]}
    pools = c.get("pools") or {}
    extra, errs = [], list(uni.get("errors") or [])
    for kind, fn in (("industries", U.by_industry), ("concepts", U.by_concept)):
        for name in pools.get(kind) or []:
            try:
                extra += [x["code"] for x in fn(name)]
            except Exception as e:  # noqa: BLE001
                errs.append(f"{kind} {name}: {str(e)[:100]}")
    extra += [str(x) for x in pools.get("codes") or []]
    allrows = {r["code"]: r for r in uni["rows"]}
    for code in extra:
        if code not in cands and code in allrows:
            cands[code] = {**allrows[code], "pool": True}
    held = {h["code"] for h in ledger.holdings_rows(derive=False)}
    rej = sc["rejected"] + [{"code": k, "reason": "已持仓（持仓不进观察池）"} for k in list(cands) if k in held]
    for k in held:
        cands.pop(k, None)
    doc = {"source": uni["source"], "stale": bool(uni.get("stale")), "as_of": uni.get("as_of"), "count": len(uni["rows"]),
           "rows": list(cands.values()), "rejected": rej, "rules": c.get("screen"), "errors": errs}
    pack.write_json("select/universe.json", "universe", C.jsonable(doc), name="select/universe", as_of=uni.get("as_of"),
                    sources=[uni["source"]], errors=[{"item": "universe", "error": e} for e in errs], critical=False)
    return doc


# ================================================================ 指标

def kline_metrics(rows) -> dict | None:
    closes = [_f(r.get("close")) for r in rows if _f(r.get("close"))]
    if len(closes) < 25:
        return None
    highs = [_f(r.get("high")) or 0 for r in rows]
    lows = [_f(r.get("low")) or 0 for r in rows]
    vols = [_f(r.get("volume")) or 0 for r in rows]
    last = closes[-1]

    def chg(n):
        return round((last / closes[-1 - n] - 1) * 100, 2) if len(closes) > n and closes[-1 - n] else None
    h60, l60 = max(highs[-60:]), min(x for x in lows[-60:] if x)
    h120 = max(highs[-120:])
    base = vols[-25:-5]
    tr = [(highs[i] - lows[i]) / closes[i] * 100 for i in range(len(closes) - 20, len(closes)) if closes[i]]
    peak, mdd = closes[-60] if len(closes) >= 60 else closes[0], 0.0
    for x in closes[-60:]:
        peak = max(peak, x)
        mdd = min(mdd, x / peak - 1)
    ma20 = sum(closes[-20:]) / 20
    ma60 = sum(closes[-60:]) / 60 if len(closes) >= 60 else None
    v60 = vols[-65:-5]
    return {"date": rows[-1].get("date"), "close": last, "bars": len(closes),
            "weekly_return_pct": chg(5), "return_4w_pct": chg(20), "return_60d_pct": chg(60), "return_120d_pct": chg(120),
            "vol_ratio_5_60": round((sum(vols[-5:]) / 5) / (sum(v60) / len(v60)), 2) if v60 and sum(v60) else None,
            "position_pct_from_high": round((last / h60 - 1) * 100, 1) if h60 else None,
            "position_in_60d_range_pct": round((last - l60) / (h60 - l60) * 100, 1) if h60 > l60 else None,
            "drop_from_120d_high_pct": round((last / h120 - 1) * 100, 1) if h120 else None,
            "upside_to_high_pct": round((h120 / last - 1) * 100, 1) if last else None,
            "turnover_ratio_vs_ma20": round((sum(vols[-5:]) / 5) / (sum(base) / len(base)), 2) if base and sum(base) else None,
            "vol_ratio_1d": round(vols[-1] / (sum(vols[-21:-1]) / 20), 2) if sum(vols[-21:-1]) else None,
            "atr20_pct": round(sum(tr) / len(tr), 2) if tr else None,
            "max_drawdown_60d_pct": round(mdd * 100, 1),
            "ma20": round(ma20, 3), "ma60": round(ma60, 3) if ma60 else None, "above_ma20": last >= ma20,
            "above_ma60": None if ma60 is None else last >= ma60,
            "high_60d": h60, "low_60d": l60, "high_120d": h120}


def _clip01(x):
    return max(0.0, min(1.0, x))


def lens_cards(code, name, u: dict, m: dict, as_of, sector: dict, drill_data: dict | None, extra: dict | None = None) -> dict:
    """一只候选的 select.* 信号卡（lid → card）。extra：{industry, fin, themes}（selection_themes.apply 的结果）。"""
    lid_ok = {e["id"] for e in RG.entries("select")}
    out = {}
    ex = extra or {}
    fin = ex.get("fin") or {}

    def put(lid, st, direction, summary, facts):
        if lid in lid_ok:
            out[lid] = LZ.card(lid, code, name, as_of, st, direction, summary, facts)

    wr, r4 = m.get("weekly_return_pct"), m.get("return_4w_pct")
    pos = m.get("position_pct_from_high")
    put("select.weekly_return", _clip01(abs(wr or 0) / 15 + (0.3 if (pos or 0) < -25 else 0)), LZ._dir(wr, 0.5),
        f"本周 {wr:+.1f}%，近 4 周 {(r4 or 0):+.1f}%，距 60 日高点 {pos}%（60 日区间位置 {m.get('position_in_60d_range_pct')}%），距 120 日高点 {m.get('drop_from_120d_high_pct')}%",
        {k: m.get(k) for k in ("weekly_return_pct", "return_4w_pct", "return_60d_pct", "position_pct_from_high",
                               "position_in_60d_range_pct", "drop_from_120d_high_pct", "above_ma20", "above_ma60")})
    tv = m.get("turnover_ratio_vs_ma20")
    put("select.weekly_turnover", _clip01(((tv or 1) - 1) / 3), "positive" if (tv or 0) > 1.5 else "neutral",
        f"本周日均量 / 前 20 日均量 = {tv}；最近一日量比 {m.get('vol_ratio_1d')}；当日换手 {u.get('turnover_rate')}%",
        {"turnover_ratio_vs_ma20": tv, "vol_ratio_1d": m.get("vol_ratio_1d"), "turnover_rate": u.get("turnover_rate"),
         "amount_yi": round((u.get("amount") or 0) / 1e8, 2)})
    put("select.volatility", _clip01((m.get("atr20_pct") or 0) / 8), "neutral",
        f"ATR20 {m.get('atr20_pct')}%，近 60 日最大回撤 {m.get('max_drawdown_60d_pct')}%",
        {"atr20_pct": m.get("atr20_pct"), "max_drawdown_60d_pct": m.get("max_drawdown_60d_pct")})
    pe, pb = u.get("pe_ttm"), u.get("pb")
    flags = []
    if pe is None or pe <= 0:
        flags.append("PE TTM 为负或缺失，估值锚失效")
    elif pe > 100:
        flags.append(f"PE TTM {pe:g}× 偏高，估值锚弱")
    fin_txt = (f"；{fin['period'][:7]} 累计净利 {fin.get('np_yi')} 亿（同比 {fin.get('np_yoy')}%），营收同比 {fin.get('rev_yoy')}%"
               if fin else "；季报：接口不可用或无数据")
    put("select.valuation", 0.6 if flags else 0.3, "negative" if flags else "neutral",
        f"PE TTM {pe}，PB {pb}，总市值 {round((u.get('total_mv') or 0) / 1e8)} 亿" + fin_txt + (f"；{'；'.join(flags)}" if flags else ""),
        {"pe_ttm": pe, "pb": pb, "total_mv_yi": round((u.get("total_mv") or 0) / 1e8, 1), "risk_flags": flags,
         "np_yi": fin.get("np_yi"), "np_yoy_pct": fin.get("np_yoy"), "rev_yoy_pct": fin.get("rev_yoy"), "report_period": fin.get("period")})
    th = ex.get("themes") or []
    put("select.theme", _clip01(0.3 + 0.2 * len(th)) if th else 0.1, "positive" if th else "neutral",
        "；".join(f"【{t['label']}】{t['why']}" for t in th) or "四类线索均未命中（自定义池）",
        {"themes": [t["id"] for t in th], "details": th})
    ind = u.get("industry")
    srank = sector.get("rank", {}).get(ind)
    put("select.sector", _clip01(1 - (srank or sector.get("n", 1)) / max(sector.get("n", 1), 1) + 0.1) if srank else 0.1,
        "neutral", f"行业 {ind or '未知'}：本周中位涨幅 {sector.get('median', {}).get(ind)}%，排名 {srank or '-'}/{sector.get('n') or '-'}"
        + (f"；今日资金榜 {sector['flow'][ind]}" if ind in (sector.get("flow") or {}) else ""),
        {"industry": ind, "sector_rank": srank, "sector_n": sector.get("n"), "sector_weekly_median_pct": sector.get("median", {}).get(ind),
         "sector_flow_today": (sector.get("flow") or {}).get(ind)})
    put("select.expected_return", _clip01((m.get("upside_to_high_pct") or 0) / 60), "neutral",
        f"距 120 日高点空间 {m.get('upside_to_high_pct')}%（参考，不是目标价）",
        {"upside_to_high_pct": m.get("upside_to_high_pct"), "high_120d": m.get("high_120d"), "close": m.get("close")})
    d = drill_data or {}
    if "flow" in d or "margin" in d:
        ff = d.get("flow") or []
        net5 = sum(_f(x.get("main_net")) or 0 for x in ff[-5:]) if ff else None
        net_prev = sum(_f(x.get("main_net")) or 0 for x in ff[-10:-5]) if len(ff) >= 10 else None
        turn = None if net5 is None or net_prev is None else (net5 > 0 >= net_prev)
        mg = d.get("margin") or []
        rz = (mg[0].get("rz_balance") or 0) - (mg[-1].get("rz_balance") or 0) if len(mg) >= 2 else None
        put("select.fund_flow", _clip01(0.3 + (0.4 if turn else 0) + abs(net5 or 0) / 1e9), LZ._dir(net5),
            (f"近 5 日主力 {round((net5 or 0) / 1e8, 2)} 亿，前 5 日 {round((net_prev or 0) / 1e8, 2) if net_prev is not None else '-'} 亿"
             + ("，资金转向流入" if turn else "") if ff else "资金流：接口不可用")
            + (f"；融资余额 {len(mg)} 日变化 {round(rz / 1e8, 2)} 亿" if rz is not None else "；两融：无数据"),
            {"main_net_5d_yi": round(net5 / 1e8, 2) if net5 is not None else None,
             "main_net_prev5d_yi": round(net_prev / 1e8, 2) if net_prev is not None else None, "fund_turn": turn,
             "margin_change_yi": round(rz / 1e8, 2) if rz is not None else None, "flow_gap": None if ff else "接口不可用"})
    else:
        put("select.fund_flow", 0, "neutral", NOT_DRILLED, {"drilled": False})
    if "ann" in d:
        anns = d.get("ann") or []
        titles = [LZ._clip(a.get("title"), 70) for a in anns][:8]
        text = " ".join(titles)
        pos_, neg_ = sum(w in text for w in LZ.POS_WORDS), sum(w in text for w in LZ.NEG_WORDS)
        put("select.event", _clip01(0.2 + 0.2 * min(len(titles), 3) / 3 + 0.2 * (pos_ + neg_ > 0)),
            "positive" if pos_ > neg_ else "negative" if neg_ > pos_ else "neutral",
            "；".join(titles[:4]) or "近 7 日无公告", {"titles": titles, "n": len(anns), "keyword_pos": pos_, "keyword_neg": neg_})
    else:
        put("select.event", 0, "neutral", NOT_DRILLED, {"drilled": False})
    if "profile" in d:
        prof = d.get("profile") or ""
        put("select.horizon_fit", 0.5 if prof else 0.2, "neutral",
            f"行业 {ind or '未知'}；资料：{LZ._clip(prof, 220) if prof else '无资料档案'}",
            {"industry_tier": ind, "drivers": LZ._clip(prof, 600) if prof else None})
    else:
        put("select.horizon_fit", 0, "neutral", NOT_DRILLED, {"drilled": False})
    return out


def sector_stats(metrics: dict, universe_rows: dict) -> dict:
    by = {}
    for code, m in metrics.items():
        ind = (universe_rows.get(code) or {}).get("industry")
        if ind and m.get("weekly_return_pct") is not None:
            by.setdefault(ind, []).append(m["weekly_return_pct"])
    med = {k: round(statistics.median(v), 2) for k, v in by.items() if len(v) >= 3}
    order = sorted(med, key=lambda k: -med[k])
    flow = {}
    try:
        from fw.sources import capital
        for s in capital.sina_sector_flow("industry", 100):
            flow[s["name"]] = f"涨跌 {s.get('pct')}%、主力 {round((s.get('main_net') or 0) / 1e8, 1)} 亿"
    except Exception:  # noqa: BLE001
        pass
    return {"median": med, "rank": {k: i + 1 for i, k in enumerate(order)}, "n": len(order), "flow": flow}


def compute_signals(trade_date, universe: dict, job_run_id=None, state_file=None, workers=4) -> dict:
    """候选 → 日 K → 日 K 相关过滤 → 信号卡（未下钻）。返回 {cards: {code: candidate_card}, rejected, metrics, sector}。"""
    from fw.sources import batch
    c = cfg()
    sc = c.get("screen") or {}
    rows = {r["code"]: r for r in universe["rows"]}
    kb = batch.kline_batch(list(rows), count=int((c.get("selection") or {}).get("kline_count", 130)),
                           end=C.compact_date(trade_date), workers=workers)
    end = C.compact_date(trade_date)
    metrics, rejected = {}, []
    for code, kr in kb["rows"].items():
        kr = [r for r in kr if str(r.get("date", "")).replace("-", "")[:8] <= end]
        if rows[code].get("pool"):
            pass
        elif len(kr) < int(sc.get("min_listing_days", 60)):
            rejected.append({"code": code, "reason": f"上市不足 {sc.get('min_listing_days', 60)} 个交易日（日K {len(kr)} 根）"})
            continue
        m = kline_metrics(kr)
        if not m:
            rejected.append({"code": code, "reason": "日K不足 25 根"})
            continue
        if not rows[code].get("pool") and sc.get("max_return_20d_pct") is not None and (m.get("return_4w_pct") or 0) > sc["max_return_20d_pct"]:
            rejected.append({"code": code, "reason": f"近 20 日涨幅 {m['return_4w_pct']}% > {sc['max_return_20d_pct']}%"})
            continue
        metrics[code] = m
    rejected += [{"code": k, "reason": f"日K不可用：{v[:80]}"} for k, v in kb["errors"].items()]
    errs = []
    tctx = TH.apply(metrics, rows, c, errs, today=C.norm_date(trade_date))
    extra = tctx.pop("extra")
    rows_i = {k: {**rows[k], "industry": (extra.get(k) or {}).get("industry") or rows[k].get("industry")} for k in rows}
    sector = sector_stats(metrics, rows_i)
    if tctx["cfg"].get("only_themed"):
        for code in [k for k in metrics if not extra[k]["themes"] and not rows[k].get("pool")]:
            rejected.append({"code": code, "reason": "四类选股线索均未命中"})
            metrics.pop(code)
    cards = {code: candidate_card(code, rows[code], m, trade_date, sector, None, extra.get(code)) for code, m in metrics.items()}
    _compress(cards, trade_date, state_file)
    tctx["errors"] = errs
    return {"cards": cards, "rejected": rejected, "metrics": metrics, "sector": sector,
            "extra": {k: extra[k] for k in metrics}, "theme_ctx": tctx,
            "kline": {"fetched": len(kb["rows"]) - kb["from_cache"], "from_cache": kb["from_cache"], "errors": len(kb["errors"])}}


def candidate_card(code, u, m, trade_date, sector, drill_data, extra: dict | None = None) -> dict:
    if extra and extra.get("industry"):
        u = {**u, "industry": extra["industry"]}
    lc = lens_cards(code, u.get("name"), u, m, trade_date, sector, drill_data, extra)
    flags = (lc.get("select.valuation") or {}).get("facts", {}).get("risk_flags") or []
    ff = (lc.get("select.fund_flow") or {}).get("facts") or {}
    return {"id": f"select.{code}.{C.compact_date(trade_date)}", "code": code, "name": u.get("name") or code,
            "industry": u.get("industry"), "as_of": trade_date, "compression": "full",
            "strength": max([x["strength"] for x in lc.values()] or [0]),
            "weekly_return_pct": m.get("weekly_return_pct"), "return_4w_pct": m.get("return_4w_pct"),
            "position_pct_from_high": m.get("position_pct_from_high"), "turnover_ratio_vs_ma20": m.get("turnover_ratio_vs_ma20"),
            "fund_turn": ff.get("fund_turn"), "sector_rank": (lc.get("select.sector") or {}).get("facts", {}).get("sector_rank"),
            "lenses": lc, "evidences": sorted({k for x in lc.values() for k in x["evidence_keys"]}), "risk_flags": flags,
            "themes": [t["id"] for t in (extra or {}).get("themes") or []], "fin": (extra or {}).get("fin"), "metrics": m}


def _compress(cards: dict, trade_date, state_file=None, write=True):
    reg = RG.by_id()
    allc = [x for cc in cards.values() for x in cc["lenses"].values()]
    state = CP.load_state(state_file)
    audit = CP.compress(allc, reg, state, trade_date=C.norm_date(trade_date), run_tag="select")
    for cc in cards.values():
        lv = [x["compression"] for x in cc["lenses"].values()]
        cc["compression"] = "full" if "full" in lv else "brief" if "brief" in lv else "unchanged"
    if write:
        CP.save_state(state, state_file)
        CP.save_audit(C.norm_date(trade_date), "select", audit)


def drill(trade_date, codes, sig: dict, universe: dict, state_file=None) -> dict:
    """为初筛选中的代码取资金流 / 两融 / 公告 / 资料，重建信号卡。返回 {code: errors}。"""
    from fw.sources import archive, batch
    from fw.collectors import archive_dirs
    rows = {r["code"]: r for r in universe["rows"]}
    errs = {}
    ff = batch.fund_flow_batch(codes, 10)
    try:
        mg = batch.margin_batch(codes, 5)
    except Exception as e:  # noqa: BLE001
        mg = {"rows": {}, "errors": {c: f"两融批量失败：{str(e)[:80]}" for c in codes}}
    dirs = archive_dirs()
    try:
        an = batch.announcements_batch(codes, 7)
    except Exception as e:  # noqa: BLE001
        an = {"rows": {}, "errors": {c: str(e)[:80] for c in codes}}
    try:
        batch.profile_batch(codes)
    except Exception as e:  # noqa: BLE001
        errs["_profile"] = str(e)[:120]
    for code in codes:
        p = os.path.join(dirs["profiles"], f"{archive.file_key(code)}.md")
        prof = ""
        if os.path.exists(p):
            with open(p, encoding="utf-8") as f:
                prof = f.read()
        dd = {"flow": ff["rows"].get(code), "margin": mg["rows"].get(code), "ann": an["rows"].get(code) or [],
              "profile": _profile_digest(prof)}
        sig["cards"][code] = candidate_card(code, rows[code], sig["metrics"][code], trade_date, sig["sector"], dd,
                                            (sig.get("extra") or {}).get(code))
        e = [x for x in (ff["errors"].get(code), an["errors"].get(code)) if x]
        if e:
            errs[code] = "；".join(e)
    _compress({c: sig["cards"][c] for c in codes}, trade_date, state_file)
    return errs


def _profile_digest(md: str) -> str:
    if not md:
        return ""
    keep = []
    for line in md.splitlines():
        s = line.strip()
        if not s or s.startswith("---"):
            continue
        keep.append(s)
        if sum(len(x) for x in keep) > 900:
            break
    return " ".join(keep)[:900]


def save_cards(trade_date, sig: dict, job_run_id=None, name="select/cards"):
    DailyPack(trade_date, job_run_id).write_json(f"{name}.json", "select_cards", C.jsonable(
        {"cards": list(sig["cards"].values()), "rejected": sig.get("rejected"), "sector": sig.get("sector"),
         "theme_ctx": sig.get("theme_ctx")}),
        name=name, critical=False)


def one_line(cc: dict) -> str:
    """初筛用的一行卡（全部候选都进模型视野）。"""
    m = cc.get("metrics") or {}
    v = (cc["lenses"].get("select.valuation") or {}).get("facts") or {}
    s = (cc["lenses"].get("select.sector") or {}).get("facts") or {}
    th = "、".join(TH.THEMES[t] for t in cc.get("themes") or []) or "无"

    def p(x):
        return "-" if x is None else f"{x:+.1f}%"
    return (f"{cc['code']} {cc['name']}｜{cc.get('industry') or '-'}（行业周排名 {s.get('sector_rank') or '-'}/{s.get('sector_n') or '-'}）"
            f"｜线索：{th}"
            f"｜周 {p(m.get('weekly_return_pct'))} 4周 {p(m.get('return_4w_pct'))} 60日 {p(m.get('return_60d_pct'))} 120日 {p(m.get('return_120d_pct'))}"
            f"｜距120日高 {m.get('drop_from_120d_high_pct')}% 区间位 {m.get('position_in_60d_range_pct')}%"
            f"｜量 5/60日 {m.get('vol_ratio_5_60')}× ATR {m.get('atr20_pct')}%"
            f"｜PE {v.get('pe_ttm')} 市值 {v.get('total_mv_yi')}亿 净利同比 {v.get('np_yoy_pct') if v.get('np_yoy_pct') is not None else '-'}%"
            + (f"｜⚠{'；'.join(cc['risk_flags'])}" if cc.get("risk_flags") else ""))
