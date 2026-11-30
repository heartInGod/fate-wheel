"""周度选股的四类线索（3–6 个月数据）：强势行业优质股、超跌优质股、新情绪、新政策利好。

只打标签、不做选股决策：每只候选给出命中的线索与一句依据，写进信号卡 select.theme；
signals/universe.json 的 themes.only_themed=true 时，四类都不命中的候选不进模型初筛（自定义池 pools 里的代码除外）。

数据（都已有缓存，不新增接口）：
  日 K 近 130 根（selection.compute_signals 已批量取）→ 个股 20/60/120 日涨幅、回撤、区间位置、5 日 / 60 日量比
  全市场季报（engine.industry_heat.fetch_period：最新报告期与上年同期的营收、归母净利、东财二级行业）→ 质量
  政策事件（data/config/policy_signals.json → engine.policy_signal.compute，按日期衰减）→ 行业 / 个股政策分
阈值全部在 signals/universe.json 的 themes 段，缺省见 DEFAULTS。
"""
from __future__ import annotations

import datetime
import statistics

from fw import common as C

THEMES = {"strong_sector": "强势行业优质股", "oversold": "超跌优质股", "sentiment": "新情绪", "policy": "新政策利好"}

DEFAULTS = {
    "only_themed": True,
    "quality": {"min_np_yoy": -20, "min_rev_yoy": -15, "pe_max": 80},
    "strong_sector": {"top_n": 12, "min_members": 5, "max_return_20d": 25},
    "oversold": {"max_drop_120d": -30, "max_range_pos": 35, "min_return_5d": -3, "min_np_yoy": 0, "pe_max": 60},
    "sentiment": {"min_vol_5_60": 1.8, "min_return_5d": 3, "max_return_120d": 40},
    "policy": {"min_pts": 0.3, "max_age_days": 60},
}


def cfg(c: dict | None) -> dict:
    t = (c or {}).get("themes") or {}
    out = {}
    for k, v in DEFAULTS.items():
        out[k] = {**v, **(t.get(k) or {})} if isinstance(v, dict) else t.get(k, v)
    return out


def _f(v):
    return C.to_float(v)


def _yoy(a, b):
    a, b = _f(a), _f(b)
    if a is None or not b or b <= 0:
        return None
    return round((a / b - 1) * 100, 1)


# ================================================================ 数据

def fundamentals(errors: list) -> dict:
    """code → {period, industry, np_yi, np_yoy, rev_yoy}（最新季报累计 vs 上年同期）。接口不可用返回空，并记 errors。"""
    from fw.engine import industry_heat as IH
    _, _, q, q0 = IH.periods()
    try:
        cur, prev = IH.fetch_period(q), IH.fetch_period(q0)
    except Exception as e:  # noqa: BLE001
        errors.append(f"季报接口不可用（{q}）：{str(e)[:100]}")
        return {}
    out = {}
    for code, (rev, np_, ind) in cur.items():
        p = prev.get(code) or [None, None, None]
        out[code] = {"period": q, "industry": ind, "np_yi": None if _f(np_) is None else round(_f(np_) / 1e8, 2),
                     "np_yoy": _yoy(np_, p[1]), "rev_yoy": _yoy(rev, p[0])}
    return out


def policy_map(errors: list, today: str | None = None) -> dict:
    """{"industries": {行业: {pts, latest, why}}, "stocks": {code: {...}}}；政策事件按日期衰减（engine.policy_signal）。"""
    from fw.engine import policy_signal as PS
    try:
        r = PS.compute(PS.load_events(), today=today)
    except Exception as e:  # noqa: BLE001
        errors.append(f"政策信号不可用：{str(e)[:100]}")
        return {"industries": {}, "stocks": {}}

    def pack(d):
        out = {}
        for k, v in (d or {}).items():
            items = sorted(v.get("items") or [], key=lambda x: x.get("date") or "", reverse=True)
            out[k] = {"pts": v.get("pts") or 0, "latest": items[0].get("date") if items else None,
                      "why": "；".join(f"{x.get('date', '')[5:]} {x.get('why')}" for x in items[:2])}
        return out
    return {"industries": pack(r.get("industries")), "stocks": pack(r.get("stocks"))}


# ================================================================ 行业趋势（3–6 个月）

def industry_trends(metrics: dict, ind_of: dict, sc: dict) -> dict:
    """按行业汇总个股 20/60/120 日涨幅中位数与站上 MA60 占比，综合分排名；前 top_n 且 60 日中位为正的记为强势行业。"""
    by = {}
    for code, m in metrics.items():
        ind = ind_of.get(code)
        if ind:
            by.setdefault(ind, []).append(m)
    stats = {}
    for ind, ms in by.items():
        if len(ms) < int(sc.get("min_members", 5)):
            continue

        def med(k):
            v = [m[k] for m in ms if m.get(k) is not None]
            return round(statistics.median(v), 1) if v else None
        above = [m.get("above_ma60") for m in ms if m.get("above_ma60") is not None]
        r20, r60, r120 = med("return_4w_pct"), med("return_60d_pct"), med("return_120d_pct")
        breadth = round(sum(above) / len(above) * 100) if above else None
        score = (0.3 * (r20 or 0) + 0.4 * (r60 or 0) + 0.3 * (r120 or 0) + 0.2 * ((breadth or 50) - 50))
        stats[ind] = {"n": len(ms), "r20": r20, "r60": r60, "r120": r120, "breadth_ma60": breadth, "score": round(score, 1)}
    order = sorted(stats, key=lambda k: -stats[k]["score"])
    for i, k in enumerate(order, 1):
        stats[k]["rank"] = i
    strong = [k for k in order if (stats[k]["r60"] or 0) > 0][:int(sc.get("top_n", 12))]
    return {"stats": stats, "strong": strong, "n": len(order)}


# ================================================================ 质量与打标签

def quality(f: dict | None, u: dict, np_min=None, pe_max=None, qc=None) -> tuple[bool, str]:
    qc = qc or DEFAULTS["quality"]
    np_min = qc["min_np_yoy"] if np_min is None else np_min
    pe_max = qc["pe_max"] if pe_max is None else pe_max
    pe = _f(u.get("pe_ttm"))
    if not f:
        return False, "无季报数据"
    desc = (f"{f['period'][:7]} 累计净利 {f['np_yi']} 亿，同比 {f['np_yoy'] if f['np_yoy'] is not None else '-'}%，"
            f"营收同比 {f['rev_yoy'] if f['rev_yoy'] is not None else '-'}%，PE {pe if pe is not None else '-'}")
    if (f.get("np_yi") or 0) <= 0:
        return False, desc + "（亏损）"
    if f.get("np_yoy") is not None and f["np_yoy"] < np_min:
        return False, desc + f"（净利同比 < {np_min}%）"
    if f.get("rev_yoy") is not None and f["rev_yoy"] < qc["min_rev_yoy"]:
        return False, desc + f"（营收同比 < {qc['min_rev_yoy']}%）"
    if pe is None or pe <= 0 or pe > pe_max:
        return False, desc + f"（PE 不在 0–{pe_max}）"
    return True, desc


def tag(code: str, u: dict, m: dict, f: dict | None, ind: str | None, trends: dict, pol: dict, tc: dict,
        today: str | None = None) -> list[dict]:
    """一只候选命中的线索：[{id, label, why}]。"""
    out = []
    qc = tc["quality"]
    ok, qwhy = quality(f, u, qc=qc)
    st = (trends.get("stats") or {}).get(ind) or {}

    s = tc["strong_sector"]
    if ind in (trends.get("strong") or []) and ok and m.get("return_60d_pct") is not None and st.get("r60") is not None \
            and m["return_60d_pct"] >= st["r60"] and (m.get("return_4w_pct") or 0) <= s["max_return_20d"]:
        out.append({"id": "strong_sector", "why": f"{ind} 行业强势第 {st.get('rank')}/{trends.get('n')}（60 日中位 {st['r60']:+}%，"
                    f"120 日 {st.get('r120')}%，站上 MA60 {st.get('breadth_ma60')}%）；个股 60 日 {m['return_60d_pct']:+}% 强于行业；{qwhy}"})

    o = tc["oversold"]
    if (m.get("drop_from_120d_high_pct") or 0) <= o["max_drop_120d"] and (m.get("position_in_60d_range_pct") or 100) <= o["max_range_pos"] \
            and (m.get("weekly_return_pct") or -99) >= o["min_return_5d"]:
        ok2, qwhy2 = quality(f, u, np_min=o["min_np_yoy"], pe_max=o["pe_max"], qc=qc)
        if ok2:
            out.append({"id": "oversold", "why": f"距 120 日高点 {m['drop_from_120d_high_pct']}%，60 日区间位置 {m.get('position_in_60d_range_pct')}%，"
                        f"本周 {m.get('weekly_return_pct'):+}%（止跌）；{qwhy2}"})

    e = tc["sentiment"]
    if (m.get("vol_ratio_5_60") or 0) >= e["min_vol_5_60"] and (m.get("weekly_return_pct") or 0) >= e["min_return_5d"] \
            and m.get("return_120d_pct") is not None and m["return_120d_pct"] <= e["max_return_120d"] and m.get("above_ma20"):
        out.append({"id": "sentiment", "why": f"近 5 日量能是前 60 日的 {m['vol_ratio_5_60']} 倍，本周 {m['weekly_return_pct']:+}%，"
                    f"120 日涨幅 {m['return_120d_pct']:+}%（低位启动）；{qwhy}" + ("" if ok else "（质量未达标，只适合短线）")})

    p = tc["policy"]
    ref = datetime.date.fromisoformat(today) if today else datetime.date.today()

    def fresh(x):
        return x and (x.get("pts") or 0) >= p["min_pts"] and x.get("latest") and \
            (ref - datetime.date.fromisoformat(x["latest"])).days <= p["max_age_days"]
    hit = (pol.get("stocks") or {}).get(code) if fresh((pol.get("stocks") or {}).get(code)) else \
        (pol.get("industries") or {}).get(ind) if fresh((pol.get("industries") or {}).get(ind)) else None
    if hit and (f or {}).get("np_yi") and f["np_yi"] > 0:
        out.append({"id": "policy", "why": f"政策 +{hit['pts']}（{hit['why']}）；{qwhy}"})
    for x in out:
        x["label"] = THEMES[x["id"]]
    return out


def apply(metrics: dict, rows: dict, c: dict, errors: list, today: str | None = None) -> dict:
    """为全部候选打标签。返回 {extra: {code: {industry, fin, themes}}, trends, policy, counts, cfg}。"""
    tc = cfg(c)
    fin = fundamentals(errors)
    ind_of = {k: (fin.get(k) or {}).get("industry") or (rows.get(k) or {}).get("industry") for k in metrics}
    trends = industry_trends(metrics, ind_of, tc["strong_sector"])
    pol = policy_map(errors, today)
    extra = {}
    for code, m in metrics.items():
        extra[code] = {"industry": ind_of.get(code), "fin": fin.get(code),
                       "themes": tag(code, rows.get(code) or {}, m, fin.get(code), ind_of.get(code), trends, pol, tc, today)}
    counts = {k: sum(1 for x in extra.values() if any(t["id"] == k for t in x["themes"])) for k in THEMES}
    counts["any"] = sum(1 for x in extra.values() if x["themes"])
    try:
        from fw.sources import sector_flow as SF
        flows = SF.summary()
    except Exception as e:  # noqa: BLE001
        errors.append(f"分行业资金不可用：{str(e)[:100]}")
        flows = None
    return {"extra": extra, "trends": trends, "policy": pol, "counts": counts, "cfg": tc, "sector_flows": flows}


def context_md(ctx: dict) -> list[str]:
    """共享上下文里的线索摘要（强势行业、政策利好行业、各类命中数）。"""
    if not ctx:
        return []
    tr = ctx.get("trends") or {}
    st = tr.get("stats") or {}
    cnt = ctx.get("counts") or {}
    pol = sorted(((k, v) for k, v in ((ctx.get("policy") or {}).get("industries") or {}).items() if (v.get("pts") or 0) > 0),
                 key=lambda kv: -kv[1]["pts"])[:10]
    return ["## 选股线索（近 3–6 个月）",
            "- 强势行业（20/60/120 日中位涨幅、站上 MA60 占比综合排名）：" + ("、".join(
                f"{k}(60日{st[k]['r60']:+}% / 120日{st[k]['r120']}% / MA60上 {st[k]['breadth_ma60']}%)" for k in tr.get("strong") or []) or "无"),
            "- 政策利好行业（按事件日期衰减）：" + ("、".join(f"{k}(+{v['pts']}，{(v.get('latest') or '')[5:]})" for k, v in pol) or "无"),
            "- 命中数：" + "，".join(f"{THEMES[k]} {cnt.get(k, 0)}" for k in THEMES) + f"；至少命中一类 {cnt.get('any', 0)} 只", ""] + _flows_md(ctx.get("sector_flows"))


def _flows_md(sf: dict | None) -> list[str]:
    """分行业资金（新浪口径，行业名与上面的东财二级行业不是一套，按方向对应）：用于确认「强势行业」是否有资金跟随。"""
    if not sf or not sf.get("industries"):
        return []
    from fw.sources import sector_flow as SF
    inds = sf["industries"]
    return (["## 分行业资金（新浪板块净流入，亿元；行业名与东财二级行业不是一套，按方向对应）"]
            + [f"- {SF.group_line(g)}" for g in sf.get("groups") or []]
            + ["- 近 5 日净流入前列：" + "、".join(f"{x['name']}({x['s5_yi']:+.0f})" for x in inds[:8]),
               "- 近 5 日净流出前列：" + "、".join(f"{x['name']}({x['s5_yi']:+.0f})" for x in inds[::-1][:8]),
               "- 资金转向：" + ("、".join(f"{x['name']}{x['state']}" for x in inds if x["state"] in ("由出转入", "由入转出")) or "无"), ""])
