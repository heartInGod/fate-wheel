"""每个 lens 的确定性构造函数：数据 → 信号卡。只算事实与强度，不给动作。

strength（0~1）只用来决定压缩档位（传多少信息），不是买卖信号强弱；方向 direction 是事实方向（涨跌 / 流入流出）。
数据缺失时卡片照常生成，summary 写「数据不可用」、strength=0（缺口不臆造）。
新增 lens：在这里加 @lens("security.xxx") 函数；只取字段的简单信号可在注册表用 builder=fields，不用写函数。
"""
from __future__ import annotations

from dataclasses import dataclass, field

from fw import common as C

BUILDERS: dict = {}

POS_WORDS = ("回购", "增持", "中标", "预增", "扭亏", "签订", "合同", "分红", "股权激励", "获批", "订单", "战略合作", "上调")
NEG_WORDS = ("减持", "问询", "立案", "处罚", "预减", "亏损", "终止", "诉讼", "冻结", "质押", "退市", "风险提示", "警示", "下调", "违规")
STRONG_WORDS = ("重组", "重大", "业绩预告", "收购", "停牌", "复牌", "定增", "要约") + POS_WORDS[:6] + NEG_WORDS[:7]


def lens(lid):
    def deco(fn):
        BUILDERS[lid] = fn
        return fn
    return deco


@dataclass
class Ctx:
    trade_date: str
    task: str
    slot: str | None
    snap: dict
    regime: dict = field(default_factory=dict)
    levels: dict = field(default_factory=dict)       # code → levels.json 条目
    core: dict = field(default_factory=dict)         # code → core_state 条目
    thesis: dict = field(default_factory=dict)       # code → thesis_state 条目
    triggers: list = field(default_factory=list)
    limits: dict = field(default_factory=dict)
    index_window: dict = field(default_factory=dict)

    @property
    def as_of(self):
        return self.snap.get("generated_at") or C.iso()


def _f(v):
    return C.to_float(v)


def _r(v, nd=2):
    v = _f(v)
    return None if v is None else round(v, nd)


def ev_key(code, lid):
    return f"sig.{code or 'market'}.{lid.split('.', 1)[1]}"


def card(lid, code, name, as_of, strength, direction, summary, facts, evidence_keys=(), raw_ref=None) -> dict:
    s = max(0.0, min(1.0, float(strength or 0)))
    keys = [ev_key(code, lid)] + [k for k in evidence_keys if k]
    return {"id": f"{'sec.' + code if code else 'mkt'}.{lid.split('.', 1)[1]}.{C.compact_date(as_of[:10]) if as_of else ''}",
            "lens": lid, "code": code, "name": name, "as_of": as_of, "compression": "full", "strength": round(s, 3),
            "direction": direction, "summary": summary[:400], "facts": facts, "evidence_keys": list(dict.fromkeys(keys)),
            "raw_ref": raw_ref, "source_hash": ""}


def missing(lid, code, name, as_of, why) -> dict:
    return card(lid, code, name, as_of, 0, "neutral", f"数据不可用（{why}）", {"available": False, "why": why})


def _dir(x, eps=0.0):
    x = _f(x)
    if x is None or abs(x) <= eps:
        return "neutral"
    return "positive" if x > 0 else "negative"


def _clip(s, n):
    s = " ".join(str(s or "").split())
    return s[:n] + ("…" if len(s) > n else "")


def kline_rows(code, trade_date, n=250):
    """本地日 K 缓存里截至 trade_date（含）的最后 n 根，不联网。"""
    from fw.sources import quotes
    rows, _ = quotes.cached_kline(code)
    end = C.compact_date(trade_date)
    return [r for r in rows if str(r.get("date", "")).replace("-", "")[:8] <= end][-n:]


def _ma(vals, n):
    return sum(vals[-n:]) / n if len(vals) >= n else None


def _chg(closes, n):
    return round((closes[-1] / closes[-1 - n] - 1) * 100, 2) if len(closes) > n and closes[-1 - n] else None


# ================================================================ 大盘

@lens("market.index_trend_2m")
def market_index_trend(ctx: Ctx, entry):
    lid = entry["id"]
    idx = (ctx.index_window or {}).get("indices") or []
    if not idx:
        return [missing(lid, None, "大盘", ctx.as_of, "index_window 未采集")]
    rows_out, main = [], None
    for it in idx:
        rows = [r for r in it.get("rows") or [] if str(r.get("date", "")).replace("-", "")[:8] <= C.compact_date(ctx.trade_date)]
        closes = [_f(r.get("close")) for r in rows if _f(r.get("close"))]
        vols = [_f(r.get("volume")) or 0 for r in rows]
        if len(closes) < 21:
            continue
        ma20, ma60 = _ma(closes, 20), _ma(closes, 60) if len(closes) >= 60 else _ma(closes, len(closes))
        x = {"name": it.get("name"), "close": closes[-1], "chg_5d_pct": _chg(closes, 5), "chg_20d_pct": _chg(closes, 20),
             "chg_40d_pct": _chg(closes, 40), "above_ma20": closes[-1] > ma20, "above_ma60": closes[-1] > ma60,
             "vol_5d_vs_20d": round(sum(vols[-5:]) / 5 / (sum(vols[-20:]) / 20), 2) if sum(vols[-20:]) else None,
             "trend": "up" if closes[-1] > ma20 > ma60 else "down" if closes[-1] < ma20 < ma60 else "range"}
        rows_out.append(x)
        main = main or x
    if not main:
        return [missing(lid, None, "大盘", ctx.as_of, "指数 K 线不足 21 根")]
    facts = {"trend": main["trend"], "above_ma20": main["above_ma20"], "above_ma60": main["above_ma60"],
             "chg_5d_pct": main["chg_5d_pct"], "indices": rows_out}
    summ = "；".join(f"{x['name']} 5日{x['chg_5d_pct']:+.1f}% 20日{(x['chg_20d_pct'] or 0):+.1f}% {'站上' if x['above_ma20'] else '跌破'}MA20 趋势{x['trend']} 量能{x['vol_5d_vs_20d']}"
                    for x in rows_out)
    return [card(lid, None, "大盘", ctx.as_of, abs(main["chg_5d_pct"] or 0) / 4 + (0.2 if main["trend"] != "range" else 0),
                 _dir(main["chg_5d_pct"], 0.3), summ, facts, raw_ref="market/index_window.json")]


@lens("market.breadth")
def market_breadth(ctx: Ctx, entry):
    lid = entry["id"]
    mr = (ctx.regime or {}).get("market_regime") or {}
    m = mr.get("metrics") or {}
    if not m:
        return [missing(lid, None, "大盘", ctx.as_of, "宽度数据缺失")]
    up = _f(m.get("up_ratio"))
    facts = {"regime": mr.get("regime"), "label": mr.get("label"), "up_ratio_pct": up, "up": m.get("up"), "down": m.get("down"),
             "limit_up": m.get("limit_up"), "limit_down": m.get("limit_down"), "turnover_yi": m.get("turnover_yi"),
             "turnover_rank_pct": m.get("turnover_rank"), "gate": mr.get("gate")}
    summ = f"{mr.get('label') or '-'}：上涨占比 {up}%，涨停 {m.get('limit_up')} 跌停 {m.get('limit_down')}，成交额 {m.get('turnover_yi')} 亿（{m.get('turnover_rank')}% 分位）"
    return [card(lid, None, "大盘", ctx.as_of, abs((up or 50) - 50) / 50, _dir((up or 50) - 50, 5), summ, facts,
                 ["regime.market"], "compute/regime.json#market_regime")]


@lens("market.fund_flow")
def market_fund_flow(ctx: Ctx, entry):
    lid = entry["id"]
    mf = ctx.snap.get("market_flow") or {}
    main, mg = mf.get("main_flow") or {}, mf.get("margin") or {}
    conn = ctx.snap.get("connect_flow") or []
    south = next((x.get("net_buy_wan") for x in conn if isinstance(x, dict) and x.get("channel") == "南向合计"), None)
    shares = ((ctx.snap.get("market_pulse") or {}).get("shares") or {})
    main_yi = _f(main.get("today_yi"))
    facts = {"main_net_yi": main_yi, "main_20d_yi": main.get("cum_yi"),
             "main_dir": None if main_yi is None else ("in" if main_yi > 0 else "out"),
             "margin_balance_yi": mg.get("balance_yi"), "margin_down_days": mg.get("down_days"),
             "south_net_yi": round(south / 1e4, 1) if south is not None else None,
             "south_dir": None if south is None else ("in" if south > 0 else "out"),
             "etf_shares": {k: shares.get(k) for k in ("summary", "total_chg_pct", "as_of") if k in shares} or None,
             "gaps": [e[:60] for e in main.get("errors") or []][:2]}
    parts = [f"主力净额 {main_yi} 亿" if main_yi is not None else "主力净额：接口不可用",
             f"两融余额 {mg.get('balance_yi')} 亿（连降 {mg.get('down_days')} 日）" if mg.get("balance_yi") else "两融：接口不可用",
             f"南向 {facts['south_net_yi']} 亿" if south is not None else "南向：接口不可用"]
    st = min(1.0, (abs(main_yi) / 300 if main_yi else 0) + ((mg.get("down_days") or 0) >= 3) * 0.3 + (abs(south or 0) / 1e6))
    return [card(lid, None, "大盘", ctx.as_of, st, _dir(main_yi if main_yi is not None else south), "；".join(parts), facts,
                 raw_ref="market/breadth.json")]


@lens("market.sector_heat")
def market_sector(ctx: Ctx, entry):
    lid = entry["id"]
    sin, sout = ctx.snap.get("sector_flow_in") or [], ctx.snap.get("sector_flow_out") or []
    if not sin and not sout:
        return [missing(lid, None, "大盘", ctx.as_of, "板块资金接口不可用")]
    hot = [s.get("name") for s in sin + sout if (_f(s.get("pct")) or 0) >= 4]
    facts = {"top_in": [s.get("name") for s in sin[:5]], "top_out": [s.get("name") for s in sout[:5]], "hot": hot,
             "detail_in": [{"name": s.get("name"), "pct": s.get("pct"), "main_net_yi": _r((_f(s.get("main_net")) or 0) / 1e8, 1),
                            "leader": s.get("leader")} for s in sin[:5]]}
    summ = ("流入 " + "、".join(f"{s.get('name')}({_r(s.get('pct'), 1)}%)" for s in sin[:5])
            + "；流出 " + "、".join(f"{s.get('name')}({_r(s.get('pct'), 1)}%)" for s in sout[:5])
            + (f"；涨幅≥4%：{'、'.join(hot)}" if hot else ""))
    return [card(lid, None, "大盘", ctx.as_of, 0.2 + len(hot) / 5, "neutral", summ, facts, raw_ref="market/sector_flow.json")]


@lens("market.sector_flow")
def market_sector_flow(ctx: Ctx, entry):
    """分行业资金变化：全行业总览一张 + signals/sector_groups.json 每个关注分组一张（code=grp:<分组>）。
    分组方向取近 5 日净流入正负（量小记 neutral），近 5 日由出转入 / 由入转出即方向翻转，算信号变化。"""
    from fw.sources import sector_flow as SF
    lid = entry["id"]
    sf = ctx.snap.get("sector_flows") or {}
    if not sf.get("industries"):
        return [missing(lid, None, "大盘", ctx.as_of, "板块资金接口不可用" + (f"：{sf['errors'][0]}" if sf.get("errors") else ""))]
    inds = sf["industries"]
    when = f"{sf.get('date')}{'（盘中累计）' if sf.get('live') else ''}"

    def nm(x):
        return f"{x['name']}({x['s5_yi']:+.0f}亿)"
    turn = [x for x in inds if x["state"] in ("由出转入", "由入转出")]
    summ = (f"截至 {when} 近 5 日净流入前列：" + "、".join(nm(x) for x in inds[:5])
            + "；净流出前列：" + "、".join(nm(x) for x in inds[::-1][:5])
            + (f"；资金转向：{'、'.join(x['name'] + x['state'] for x in turn[:8])}" if turn else ""))
    facts = {"state": "|".join(sf.get("top_in") or []) + "/" + "|".join(sf.get("top_out") or []) + "/" + "|".join(sf.get("turning") or []),
             "date": sf.get("date"), "live": sf.get("live"), "unit": "亿元（新浪净流入口径）",
             "industries": [{k: x.get(k) for k in ("name", "today_yi", "s5_yi", "p5_yi", "s20_yi", "streak", "state", "rank5", "rank5_week_ago")}
                            for x in inds],
             "gaps": sf.get("errors") or []}
    out = [card(lid, None, "大盘", ctx.as_of, 0.3 + min(0.5, len(turn) / 10), "neutral", summ, facts, raw_ref="market/sector_flow.json")]
    scale = max([abs(g["s5_yi"]) for g in sf.get("groups") or []] + [1])
    for g in sf.get("groups") or []:
        small = abs(g["s5_yi"]) < max(5.0, 0.1 * scale)
        d = "neutral" if small else ("positive" if g["s5_yi"] > 0 else "negative")
        gf = {"state": g["state"] if not small else "资金平淡", **{k: g.get(k) for k in ("members", "today_yi", "s5_yi", "p5_yi", "s20_yi", "streak", "daily")}}
        out.append(card(lid, f"grp:{g['name']}", f"{g['name']}资金", ctx.as_of, 0.2 + 0.8 * abs(g["s5_yi"]) / scale, d,
                        SF.group_line(g), gf, raw_ref="market/sector_flow.json"))
    return out


@lens("market.policy")
def market_policy(ctx: Ctx, entry):
    lid = entry["id"]
    pn = ctx.snap.get("policy_news") or []
    items = [_clip(x if isinstance(x, str) else f"{x.get('time', '')} {x.get('text') or x.get('content') or ''}", 140) for x in pn]
    facts = {"n": len(items), "items": items[:10]}
    summ = f"政策/国家队快讯 {len(items)} 条" + ("：" + " | ".join(items[:3]) if items else "")
    return [card(lid, None, "大盘", ctx.as_of, min(1.0, len(items) / 10), "neutral", summ, facts, ["news.policy"] if items else [],
                 "news/policy.md")]


@lens("market.pulse")
def market_pulse(ctx: Ctx, entry):
    lid = entry["id"]
    pu = (ctx.regime or {}).get("pulse") or {}
    if not pu:
        return [missing(lid, None, "大盘", ctx.as_of, "脉搏数据缺失")]
    lv = pu.get("level")
    facts = {"level": lv, "label": pu.get("label"), "reasons": pu.get("reasons") or []}
    st = {"none": 0.1, "normal": 0.1, "watch": 0.5, "alert": 0.8, "active": 0.9}.get(lv, 0.4)
    return [card(lid, None, "大盘", ctx.as_of, st, "neutral", f"{pu.get('label')}（{lv}）：{'；'.join(pu.get('reasons') or [])}", facts,
                 ["regime.pulse"], "compute/regime.json#pulse")]


@lens("market.external")
def market_external(ctx: Ctx, entry):
    lid = entry["id"]
    ext = {k: v for k, v in ((ctx.snap.get("market_flow") or {}).get("external") or {}).items() if not isinstance(v, (dict, list))}
    ov = [i for i in ctx.snap.get("indices") or [] if str(i.get("symbol", "")).startswith(("us", "hk"))]
    if not ext and not ov:
        return [missing(lid, None, "大盘", ctx.as_of, "外盘数据缺失")]
    moves = {i.get("name"): _r(i.get("pct"), 1) for i in ov}
    facts = {"moves": moves, "external": ext}
    big = max([abs(v) for v in moves.values() if v is not None] or [0])
    summ = "、".join(f"{k} {v:+.1f}%" for k, v in moves.items() if v is not None) + ("；" + "、".join(f"{k}={v}" for k, v in ext.items()) if ext else "")
    return [card(lid, None, "大盘", ctx.as_of, big / 3, "neutral", summ, facts, raw_ref="market/indices.json")]


# ================================================================ 个股

def _q(sec, k):
    v = sec.get(k)
    return v if v is not None else (sec.get("quote") or {}).get(k)


@lens("security.announcement")
def sec_announcement(ctx: Ctx, entry, sec):
    lid, code, name = entry["id"], sec["code"], sec.get("name")
    seen, items = set(), []
    for tag, arr in (("新增", sec.get("announcements_new")), ("今日", sec.get("announcements_today")), ("近3日", sec.get("announcements_3d"))):
        for a in arr or []:
            t = (a.get("title") if isinstance(a, dict) else str(a)) or ""
            if t and t not in seen:
                seen.add(t)
                items.append({"tag": tag, "title": _clip(t, 80), "date": a.get("date") if isinstance(a, dict) else None})
    if not items:
        return [card(lid, code, name, ctx.as_of, 0, "neutral", "近 3 日无公告", {"titles": [], "n": 0})]
    text = " ".join(i["title"] for i in items)
    pos, neg = sum(w in text for w in POS_WORDS), sum(w in text for w in NEG_WORDS)
    strong = sum(w in text for w in STRONG_WORDS)
    fresh = sum(i["tag"] != "近3日" for i in items)
    st = 0.15 + 0.25 * min(strong, 2) + 0.15 * min(fresh, 2)
    summ = "；".join(f"{i['tag']} {i['title']}" for i in items[:4])
    return [card(lid, code, name, ctx.as_of, st, "positive" if pos > neg else "negative" if neg > pos else "neutral", summ,
                 {"titles": [i["title"] for i in items], "n": len(items), "fresh": fresh, "keyword_pos": pos, "keyword_neg": neg},
                 [f"ann.{code}"], f"data/announcements/{code}.md")]


@lens("security.trend_6m")
def sec_trend(ctx: Ctx, entry, sec):
    lid, code, name = entry["id"], sec["code"], sec.get("name")
    rows = kline_rows(code, ctx.trade_date)
    closes = [_f(r.get("close")) for r in rows if _f(r.get("close"))]
    if len(closes) < 60:
        return [missing(lid, code, name, ctx.as_of, f"本地日 K 只有 {len(closes)} 根（<60）")]
    w = closes[-120:]
    hi, lo = max(_f(r.get("high")) or 0 for r in rows[-120:]), min(_f(r.get("low")) or 1e18 for r in rows[-120:])
    pos = round((closes[-1] - lo) / (hi - lo) * 100, 1) if hi > lo else None
    ma20, ma60, ma120 = _ma(closes, 20), _ma(closes, 60), _ma(closes, 120)
    trend = "up" if closes[-1] > ma20 > ma60 else "down" if closes[-1] < ma20 < ma60 else "range"
    rets = [closes[i] / closes[i - 1] - 1 for i in range(len(closes) - 20, len(closes)) if closes[i - 1]]
    vol20 = round((sum(r * r for r in rets) / len(rets)) ** 0.5 * 100, 2) if rets else None
    facts = {"close": closes[-1], "date": rows[-1].get("date"), "ma20": _r(ma20, 3), "ma60": _r(ma60, 3), "ma120": _r(ma120, 3),
             "chg_20d_pct": _chg(closes, 20), "chg_60d_pct": _chg(closes, 60), "chg_120d_pct": _chg(w, len(w) - 1) if len(w) > 1 else None,
             "high_120d": hi, "low_120d": lo, "position_in_120d_pct": pos,
             "drawdown_from_high_pct": round((closes[-1] / hi - 1) * 100, 1) if hi else None,
             "daily_vol20_pct": vol20, "trend": trend, "above_ma20": closes[-1] > ma20, "above_ma60": closes[-1] > ma60,
             "position_bucket": None if pos is None else ("low" if pos < 33 else "high" if pos > 66 else "mid")}
    summ = (f"趋势 {trend}，{'站上' if facts['above_ma20'] else '跌破'}MA20 / {'站上' if facts['above_ma60'] else '跌破'}MA60；"
            f"20日 {facts['chg_20d_pct']:+.1f}% 60日 {(facts['chg_60d_pct'] or 0):+.1f}%；半年区间位置 {pos}%（距高点 {facts['drawdown_from_high_pct']}%）")
    st = 0.2 + min(0.5, abs(facts["chg_20d_pct"] or 0) / 30) + (0.2 if facts["position_bucket"] != "mid" else 0)
    return [card(lid, code, name, ctx.as_of, st, _dir(facts["chg_20d_pct"], 1), summ, facts, raw_ref=f"cache/kline/{code}")]


@lens("security.turnover_flow")
def sec_turnover_flow(ctx: Ctx, entry, sec):
    lid, code, name = entry["id"], sec["code"], sec.get("name")
    rows = kline_rows(code, ctx.trade_date)
    vols = [_f(r.get("volume")) or 0 for r in rows]
    vma = _ma(vols[:-1], 20) if len(vols) > 21 else None
    vol_now = _f(_q(sec, "volume")) or (vols[-1] if vols else None)
    vs = round((vol_now / vma - 1) * 100, 1) if vol_now and vma else None
    ff = [x for x in sec.get("fund_flow_5d") or [] if isinstance(x, dict)]
    ft = sec.get("fund_flow_today") or {}
    today_net = _f(ft.get("main_net")) if ft else None
    last_net = today_net if today_net is not None else (_f(ff[0].get("main_net")) if ff else None)
    streak, sgn = 0, None
    for x in sorted(ff, key=lambda x: x.get("date") or "", reverse=True):
        v = _f(x.get("main_net")) or 0
        s = v > 0
        if sgn is None:
            sgn = s
        if s != sgn:
            break
        streak += 1
    mg = [m for m in sec.get("margin_3d") or [] if isinstance(m, dict)]
    rz3 = sum(_f(m.get("rz_net")) or 0 for m in mg) if mg else None
    if not vols and not ff and not ft:
        return [missing(lid, code, name, ctx.as_of, "资金流与 K 线均不可用")]
    facts = {"turnover_rate": _q(sec, "turnover_rate"), "volume_ratio": _q(sec, "volume_ratio"), "volume_vs_ma20_pct": vs,
             "volume_state": None if vs is None else ("expand" if vs >= 50 else "shrink" if vs <= -40 else "normal"),
             "main_net_wan": _r((last_net or 0) / 1e4, 0) if last_net is not None else None,
             "main_net_5d_wan": _r(sum(_f(x.get("main_net")) or 0 for x in ff) / 1e4, 0) if ff else None,
             "flow_dir": None if last_net is None else ("in" if last_net > 0 else "out"),
             "flow_streak_days": streak if ff else None, "flow_streak_dir": None if sgn is None else ("in" if sgn else "out"),
             "margin_rz_net_3d_wan": _r(rz3 / 1e4, 0) if rz3 is not None else None,
             "gaps": [g for g, ok in (("资金流", bool(ff or ft)), ("两融", bool(mg) or sec.get("kind") != "stock")) if not ok]}
    summ = (f"换手 {facts['turnover_rate']}% 量比 {facts['volume_ratio']} 量能较20日均 {vs if vs is not None else '-'}%；"
            + (f"主力{'今日' if today_net is not None else '最近一日'} {facts['main_net_wan']} 万，近5日合计 {facts['main_net_5d_wan']} 万，"
               f"连续 {streak} 日{'流入' if sgn else '流出'}" if (ff or ft) else "资金流：接口不可用")
            + (f"；融资3日净买 {facts['margin_rz_net_3d_wan']} 万" if rz3 is not None else ""))
    st = min(1.0, abs(vs or 0) / 150 + (0.3 if streak >= 3 else 0) + 0.1)
    keys = [f"flow.{code}"] if ff else []
    return [card(lid, code, name, ctx.as_of, st, _dir(last_net), summ, facts, keys)]


@lens("security.tech_levels")
def sec_tech_levels(ctx: Ctx, entry, sec):
    lid, code, name = entry["id"], sec["code"], sec.get("name")
    price = _f(_q(sec, "price"))
    t = sec.get("tech") or {}
    lv = ctx.levels.get(code) or {}
    if not price or not (t or lv):
        return [missing(lid, code, name, ctx.as_of, "无现价或技术位")]
    sups = [(k, _f(v)) for k, v in lv.get("supports") or [] if _f(v) and _f(v) <= price * 1.001]
    ress = [(k, _f(v)) for k, v in lv.get("resistances") or [] if _f(v) and _f(v) >= price * 0.999]
    if not lv:
        cand = [("MA20", t.get("ma20")), ("MA60", t.get("ma60")), ("20日低", t.get("low20")), ("20日高", t.get("high20")),
                ("60日低", t.get("low60")), ("60日高", t.get("high60")), ("MA5", t.get("ma5")), ("MA10", t.get("ma10"))]
        sups = [(k, _f(v)) for k, v in cand if _f(v) and _f(v) <= price]
        ress = [(k, _f(v)) for k, v in cand if _f(v) and _f(v) > price]
    sup = max(sups, key=lambda x: x[1]) if sups else None
    res = min(ress, key=lambda x: x[1]) if ress else None
    gs = round((sup[1] / price - 1) * 100, 2) if sup else None
    gr = round((res[1] / price - 1) * 100, 2) if res else None
    crossed = []
    ma20 = _f(t.get("ma20"))
    if ma20:
        crossed.append("above_ma20" if price >= ma20 else "below_ma20")
    if _f(t.get("high20")) and price > _f(t["high20"]):
        crossed.append("above_high20")
    if _f(t.get("low20")) and price < _f(t["low20"]):
        crossed.append("below_low20")
    near = "support" if gs is not None and gs > -1.5 else "resistance" if gr is not None and gr < 1.5 else None
    facts = {"price": price, "pct": _q(sec, "pct"), "support": sup and {"name": sup[0], "price": sup[1], "gap_pct": gs},
             "resistance": res and {"name": res[0], "price": res[1], "gap_pct": gr},
             "ma20": ma20, "ma60": t.get("ma60"), "chg5_pct": t.get("chg5_pct"), "atr20_pct": lv.get("atr20_pct"),
             "thresholds": lv.get("thresholds"), "crossed": crossed, "near": near}
    summ = (f"现价 {price:g}（{_q(sec, 'pct')}%）；支撑 {sup[0] + ' ' + format(sup[1], 'g') + f'({gs:+.1f}%)' if sup else '-'}；"
            f"压力 {res[0] + ' ' + format(res[1], 'g') + f'({gr:+.1f}%)' if res else '-'}；{'、'.join(crossed) or '-'}")
    st = 0.2 + (0.4 if near else 0) + (0.3 if any(c in crossed for c in ("above_high20", "below_low20")) else 0)
    return [card(lid, code, name, ctx.as_of, st, _dir(_q(sec, "pct"), 0.5), summ, facts, [f"level.{code}"] if lv else [])]


@lens("security.core_value")
def sec_core(ctx: Ctx, entry, sec):
    lid, code, name = entry["id"], sec["code"], sec.get("name")
    c = ctx.core.get(code)
    if not c:
        return [card(lid, code, name, ctx.as_of, 0, "neutral", "不在长线估值范围（无目标价）", {"zone": None, "flag_ids": []})]
    flags = c.get("flags") or []
    keys = [f"core.{code}"] + [f"core.{code}.{f['id']}" for f in flags]
    sl = c.get("system_lean") or {}
    if sl.get("direction") and sl["direction"] != "none":
        keys.append(f"core.{code}.system_lean")
    facts = {"zone": c.get("zone"), "zone_name": c.get("zone_name"), "target": c.get("target"), "upside_pct": c.get("upside_pct"),
             "breakeven": c.get("breakeven"), "weight_pct": c.get("weight_pct"), "target_weight_pct": c.get("target_weight_pct"),
             "flag_ids": [f["id"] for f in flags], "flags": [f"{f['id']}：{f['detail']}" for f in flags],
             "system_lean": {k: sl.get(k) for k in ("direction", "size", "text")} if sl.get("direction") not in (None, "none") else None}
    summ = (f"分区 {c.get('zone_name') or c.get('zone')}，目标 {c.get('target')}（空间 {c.get('upside_pct')}%），"
            f"保本 {c.get('breakeven')}；" + "；".join(facts["flags"][:4]))
    st = 0.3 + (0.4 if "zone_changed" in facts["flag_ids"] else 0) + (0.2 if c.get("zone") in ("buy", "sell", "clear") else 0)
    return [card(lid, code, name, ctx.as_of, st, "neutral", summ, facts, keys, "compute/core_state.json")]


@lens("security.thesis")
def sec_thesis(ctx: Ctx, entry, sec):
    lid, code, name = entry["id"], sec["code"], sec.get("name")
    th = ctx.thesis.get(code) or {}
    prem = th.get("premises") or []
    if not prem and not th.get("stance"):
        return [card(lid, code, name, ctx.as_of, 0, "neutral", "无定位前提", {"statuses": [], "stale": []})]
    stale = [q.get("id") for q in prem if q.get("stale")]
    facts = {"stance": _clip(th.get("stance"), 200), "statuses": [f"{q.get('id')}:{q.get('status')}" for q in prem], "stale": stale,
             "premises": [{"id": q.get("id"), "text": _clip(q.get("text"), 80), "status": q.get("status"),
                           "age_days": q.get("age_days"), "stale": bool(q.get("stale"))} for q in prem]}
    bad = [q for q in prem if q.get("status") in ("存疑", "失效")]
    summ = "；".join(f"{q.get('id')} {_clip(q.get('text'), 40)}｜{q.get('status')}{'｜⏰待核实' if q.get('stale') else ''}" for q in prem[:4]) or "无前提"
    return [card(lid, code, name, ctx.as_of, 0.2 + 0.4 * bool(stale) + 0.3 * bool(bad), "negative" if bad else "neutral", summ, facts,
                 [f"thesis.{code}.{q.get('id')}" for q in prem], "compute/thesis_state.json")]


@lens("security.trigger")
def sec_trigger(ctx: Ctx, entry, sec):
    lid, code, name = entry["id"], sec["code"], sec.get("name")
    ts = [t for t in ctx.triggers if str(t.get("code")) == code]
    if not ts:
        return [card(lid, code, name, ctx.as_of, 0, "neutral", "本时点无规则触发", {"ids": [], "n": 0})]
    facts = {"ids": [f"{t['id']}:{t.get('status')}" for t in ts], "n": len(ts),
             "items": [{"id": t["id"], "rule": t.get("rule"), "direction": t.get("direction"), "status": t.get("status"),
                        "price": t.get("price"), "zone": t.get("zone"), "ev": t.get("ev"),
                        "evidence": _clip("；".join(t.get("evidence") or []), 160)} for t in ts]}
    new = any(t.get("status") == "new" for t in ts)
    summ = "；".join(f"{t.get('rule')}（{t.get('direction')}，{t.get('status')}）价 {t.get('price')}：{_clip('；'.join(t.get('evidence') or []), 80)}" for t in ts[:3])
    d = sum(1 if t.get("direction") in ("buy_side", "up") else -1 if t.get("direction") in ("sell_side", "down") else 0 for t in ts)
    return [card(lid, code, name, ctx.as_of, 0.8 if new else 0.3, _dir(d), summ, facts, [f"trigger.{t['id']}" for t in ts],
                 f"compute/triggers_{(ctx.slot or '').replace(':', '')}.json")]


@lens("security.risk")
def sec_risk(ctx: Ctx, entry, sec):
    lid, code, name = entry["id"], sec["code"], sec.get("name")
    price = _f(_q(sec, "price"))
    L = ctx.limits.get(code) or {}
    c = ctx.core.get(code) or {}
    states = []
    if not price:
        states.append("无报价（停牌或数据缺失）")
    up, dn = _f(_q(sec, "limit_up") or L.get("limit_up")), _f(_q(sec, "limit_down") or L.get("limit_down"))
    if price and up and price >= up - 1e-6:
        states.append("涨停")
    if price and dn and price <= dn + 1e-6:
        states.append("跌停")
    prem = _f(_q(sec, "premium_pct"))
    if prem is not None and prem > 3:
        states.append(f"溢价 {prem:.1f}% > 3%")
    for f in c.get("flags") or []:
        if f["id"].startswith("risk_") or f["id"] in ("data_block", "entry_block"):
            states.append(f"{f['id']}：{_clip(f['detail'], 60)}")
    why = L.get("max_buy_reason") or ""
    if L and (L.get("max_buy_qty") or 0) <= 0 and why:
        states.append(f"可买为 0：{_clip(why, 60)}")
    facts = {"states": states, "premium_pct": prem, "max_buy_qty": L.get("max_buy_qty"), "max_sell_qty": L.get("max_sell_qty")}
    return [card(lid, code, name, ctx.as_of, 1.0 if states else 0.0, "negative" if states else "neutral",
                 "；".join(states) or "无风险状态", facts)]


@lens("fields")
def generic_fields(ctx: Ctx, entry, sec=None):
    """builder=fields：按 sources 里的点路径从 security 数据取值（不写代码的简单信号）。"""
    lid = entry["id"]
    src = sec or {}
    facts = {}
    for path in entry.get("sources") or []:
        node = src
        for part in str(path).split("."):
            node = node.get(part) if isinstance(node, dict) else None
        facts[path] = node
    code = (sec or {}).get("code")
    if all(v is None for v in facts.values()):
        return [missing(lid, code, (sec or {}).get("name"), ctx.as_of, "字段全部为空")]
    return [card(lid, code, (sec or {}).get("name"), ctx.as_of, 0.5, "neutral",
                 "；".join(f"{k}={v}" for k, v in facts.items())[:300], facts)]
