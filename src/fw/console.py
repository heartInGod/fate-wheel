#!/usr/bin/env python3
"""控制台数据：按页签组装，由后台 fw-daemon 的 GET /api/console/<页签> 在每次请求时调用（只读本地文件，不联网）。

  portfolio   账户、行情快照、大盘脉搏、两仓、持仓（含日 K / 资料 / 公告 / 前提）、候选区、当天个股建议与已读（fw.db advices + advice_reads）
  watch       自选股（快照行情 / 技术位 / 近 30 天公告 / 近 10 天自选信号）
  core        股市追踪的分区 / 目标价 / 建议、行业景气与政策：data/derived/core_auto.json + 最新一期政策信号报告
  logs        分析日志 data/report/yyyyMMdd.md（按时点分段）+ 提醒
  operations  成交记录（fw.db operations 表）

数据来源：fw.db（db_path，持仓、账户、成交、自选股）、data/portfolio/thesis.json、cache/snapshot_latest.json（盘中 / 盘前 flow 写入）、cache/kline/、
cache/watch_tech.json、cache/commodity.json、profiles/、data/announcements/、data/report/、data/derived/。
页面打开后行情和日 K 由浏览器再从腾讯实时拉取。
"""
import datetime
import glob
import json
import os
import re

from fw.engine import signal_store as sst
from fw.sources import archive, commodity, quotes
from fw.sources import thesis as th
from fw.sources import watchlist as wl
from fw.sources._http import normalize
from fw.sources.holdings import ROOT, account, holdings
from fw.util.datamul import data_path, data_dir
from fw.sources.snapshot import CACHE_DIR


def _read(path):
    try:
        with open(path, encoding="utf-8") as f:
            return f.read()
    except OSError:
        return None


def load_snapshot():
    try:
        with open(os.path.join(CACHE_DIR, "snapshot_latest.json"), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError) as e:
        return {"errors": [f"没有行情快照（cache/snapshot_latest.json）：{e}"], "positions": []}


def load_operations():
    """成交记录（fw.db operations），新的在前；键沿用页面表头（日期,时间,操作,名称,代码,数量,价格,备注）。"""
    from fw.store import ledger

    def g(v):
        return "" if v is None else (str(int(v)) if isinstance(v, float) and v.is_integer() else str(v))
    rows = [{"日期": r["trade_date"], "时间": r["trade_time"] or "", "操作": r["op_text"] or ("买入" if r["side"] == "buy" else "卖出"),
             "名称": r["name"] or "", "代码": r["code_raw"] or r["code"], "数量": g(r["qty"]), "价格": g(r["price"]),
             "备注": r["note"] or ""} for r in ledger.operations_rows()]
    return rows[::-1]


_SEC = re.compile(r"^## +(\d{1,2}:\d{2})\s*(.*)$")


_ACTION_LINE = re.compile(r"^- *(🟢买入|🔴卖出|🔄做T) ")   # 新系统日志（fw.agent.render）里的可执行动作行
_NOTIFY_CN = {"sent": "已发送", "shadow": "影子期未发送", "none": ""}


def _notify_cn(raw: str) -> str:
    """新系统写 sent / shadow / skipped(dup) / failed:<原因>，历史日志直接写中文；统一成前端识别的中文。"""
    s = (raw or "").strip()
    low = s.lower()
    if low in _NOTIFY_CN:
        return _NOTIFY_CN[low]
    if low.startswith("skipped"):
        return "未发送（重复）"
    if low.startswith("failed"):
        return "发送失败：" + s.split(":", 1)[-1].strip()
    return s


def load_logs():
    """data/report/yyyyMMdd.md → 每天的原文 + 按 `## HH:MM 标题` 切分的段落；并抽取操作建议/提醒记录。"""
    from fw.util import names as NM
    days, alerts = [], []
    nmap = NM.name_map()
    for path in sorted(glob.glob(os.path.join(ROOT, "data", "report", "*.md")), reverse=True):
        m = re.fullmatch(r"(\d{4})(\d{2})(\d{2})\.md", os.path.basename(path))
        if not m:
            continue
        date = "-".join(m.groups())
        text = NM.annotate(_read(path) or "", nmap)   # 展示时把股票代码标注成「名称[代码]」，不改原文件
        sections, cur = [], None
        for line in text.splitlines():
            h = _SEC.match(line)
            if h:
                cur = {"time": h.group(1), "title": h.group(2).strip(), "lines": []}
                sections.append(cur)
            elif cur is not None:
                cur["lines"].append(line)
        out_secs = []
        for s in sections:
            body = "\n".join(s["lines"]).strip()
            # 兼容新旧措辞：新日志写「通知：」，历史日志写「飞书：」
            notify = _notify_cn(next((ln.split("：", 1)[-1].strip() for ln in s["lines"]
                                      if re.match(r"^\s*- *(通知|飞书)[：:]", ln)), ""))
            conclusion = next((ln.split("：", 1)[-1].strip() for ln in s["lines"]
                               if re.match(r"^\s*- *结论[：:]", ln)), "")
            signals, in_adv = [], False
            for ln in s["lines"]:
                st = ln.strip()
                if _ACTION_LINE.match(st):
                    signals.append(st[2:].strip())
                    in_adv = False
                elif re.match(r"^- *信号[：:]", st):
                    signals.append(st.split("：", 1)[-1].strip() if "：" in st else st[4:])
                    in_adv = False
                elif re.match(r"^- *建议[：:]", st):
                    rest = st.split("：", 1)[-1].strip()
                    if rest and not re.search(r"无操作建议|无建议", rest):
                        signals.append(rest)
                    in_adv = True
                elif in_adv and re.match(r"^\s{2,}- ", ln):
                    signals.append(st[2:].strip())
                elif re.match(r"^- ", st):
                    in_adv = False
            kind = ("premarket" if "盘前" in s["title"] else "close" if "收盘" in s["title"]
                    else "intraday")
            sec = {"time": s["time"], "title": s["title"], "kind": kind, "body": body,
                   "conclusion": conclusion, "notify": notify, "signals": signals}
            out_secs.append(sec)
            if signals:
                alerts.append({"date": date, "time": s["time"], "title": s["title"], "kind": kind,
                               "signals": signals, "notify": notify})
        out_secs.sort(key=lambda x: x["time"].zfill(5), reverse=True)   # 最新时点在最上面（补跑的段落追加在文件末尾，这里按时点重排；同时点保持写入顺序）
        days.append({"date": date, "markdown": text, "sections": out_secs})
    alerts.sort(key=lambda a: (a["date"], a["time"]), reverse=True)   # 操作建议：最新的在最上面
    return days, alerts


def load_klines(codes):
    """日 K（近 120 根），只读本地缓存 cache/kline/（快照 / 复查每次成功拉 K 线都会写缓存）；页面打开后浏览器再实时刷新。"""
    return {c: [[r["date"], r["open"], r["close"], r["high"], r["low"], r["volume"]] for r in quotes.cached_kline(c)[0]][-120:]
            for c in codes}


FX_CACHE = os.path.join(CACHE_DIR, "hkd_cny.json")


def hkd_rate():
    """港币兑人民币。读缓存；没有缓存时联网一次（腾讯 whHKDCNY），成功写回缓存。"""
    try:
        with open(FX_CACHE, encoding="utf-8") as f:
            cached = json.load(f).get("rate")
    except (OSError, ValueError):
        cached = None
    if cached:
        return cached
    try:
        rate = float(quotes._fetch_tencent(["whHKDCNY"]).get("whHKDCNY")[3])
        with open(FX_CACHE, "w", encoding="utf-8") as f:
            json.dump({"rate": rate, "at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")}, f)
        return rate
    except Exception:  # noqa: BLE001
        return cached


def _cached_watch_tech(codes):
    """不联网的技术位：cache/watch_tech.json（不限日期），再缺的用本地日 K 缓存现算。"""
    try:
        with open(wl.TECH_CACHE, encoding="utf-8") as f:
            cache = json.load(f).get("tech") or {}
    except (OSError, ValueError):
        cache = {}
    today = datetime.date.today().strftime("%Y%m%d")
    out = {}
    for c in codes:
        if cache.get(c):
            out[c] = cache[c]
            continue
        try:
            out[c] = wl.tech_from_klines(quotes.cached_kline(c)[0], today)
        except Exception:  # noqa: BLE001
            pass
    return out


def load_watch(snap, held):
    """自选股：名单 + 快照行情/技术位 + 近 30 天公告 + 近 10 天自选信号。快照里没有技术位的读本地缓存（不联网）。"""
    items = [w for w in wl.watchlist() if w["code"] not in held]
    if not items:
        return []
    rows = {r["code"]: r for r in snap.get("watchlist") or []}
    miss = [w["code"] for w in items if not (rows.get(w["code"]) or {}).get("tech")]
    tech = _cached_watch_tech(miss) if miss else {}
    codes = {w["code"] for w in items}
    sigs = {}
    for path in sorted(glob.glob(os.path.join(sst.SIG_DIR, "*.jsonl")))[-10:]:
        day = os.path.basename(path)[:8]
        for sg in sst.load_signals(day).values():
            if sg.get("code") in codes and sg.get("type") in sst.WATCH_TYPES:
                sigs.setdefault(sg["code"], []).append({
                    "date": day, "time": sg.get("time"), "label": sg.get("label"), "price": sg.get("price"),
                    "zone": sg.get("zone"), "qty": sg.get("qty"), "decision": sg.get("decision"),
                    "sent": sg.get("sent"), "reason": sg.get("reason"), "note": sg.get("decision_note")})
    out = []
    for w in items:
        c = w["code"]
        r = rows.get(c)
        out.append({**w, "key": archive.file_key(c), "tencent": normalize(c)["tencent"], "snap": r,
                    "tech": (r or {}).get("tech") or tech.get(c),
                    "announcements": archive.read_announcements(c, 30)[:8],
                    "signals": sorted(sigs.get(c, []), key=lambda x: (x["date"], x["time"] or ""), reverse=True)})
    return out


GROUP_LABEL = {"core": "长线", "trade": "交易", "watch": "待观察"}


def _checks(s, cfg):
    """长线准入条件逐项检查（口径同 core_value.screen / etf_value.judge）：[(条件, 实际值, 是否通过)]。"""
    def ok(v, f):
        return None if v is None else bool(f(v))
    if s.get("kind") == "etf":
        e = cfg.get("etf") or {}
        hist, amt, sc, fee = s.get("hist_years"), s.get("amount_wan"), s.get("scale_yi"), s.get("fee_pct")
        return [
            (f"估值历史 ≥ {e.get('hist_min_years')} 年", f"{hist} 年" if hist is not None else "-", ok(hist, lambda v: v >= e.get("hist_min_years", 5))),
            (f"PE 异常天数 ≤ {e.get('bad_share_max')}%", f"{s.get('bad_share')}%", ok(s.get("bad_share"), lambda v: v <= e.get("bad_share_max", 20))),
            (f"指数盈利年化 ≥ {e.get('earn_cagr_min')}%", f"{s.get('earn_cagr')}%（{s.get('earn_years')} 年）", ok(s.get("earn_cagr"), lambda v: v >= e.get("earn_cagr_min", 0))),
            (f"规模 ≥ {e.get('min_scale_yi')} 亿", f"{sc} 亿", ok(sc, lambda v: v >= e.get("min_scale_yi", 20))),
            (f"成交额 ≥ {e.get('min_amount_wan')} 万", f"{amt} 万", ok(amt, lambda v: v >= e.get("min_amount_wan", 3000))),
            (f"管理费 ≤ {e.get('fee_max_pct')}%", f"{fee}%", ok(fee, lambda v: v <= e.get("fee_max_pct", 0.6))),
        ]
    if "roe_last" not in s and "cap_yi" not in s:
        return []
    pe_max = s.get("pe_max_used") or cfg.get("pe_max")
    fin = any(k in (s.get("industry") or "") for k in ("银行", "证券", "保险", "多元金融"))
    r1, r0, ry = s.get("roe_last"), s.get("roe_prev"), s.get("roe_ytd_ann")
    f1 = lambda v: f"{v:.1f}%" if isinstance(v, (int, float)) else "-"   # noqa: E731
    return [
        (f"市值 ≥ {cfg.get('min_cap_yi')} 亿", f"{s.get('cap_yi')} 亿", ok(s.get("cap_yi"), lambda v: v >= cfg.get("min_cap_yi", 150))),
        (f"年报 ROE 前年 ≥ {cfg.get('roe_prev_min')}% / 去年 ≥ {cfg.get('roe_last_min')}%", f"{f1(r0)} / {f1(r1)}",
         None if r0 is None or r1 is None else r0 >= cfg.get("roe_prev_min", 10) and r1 >= cfg.get("roe_last_min", 12)),
        (f"今年 ROE 年化 ≥ {cfg.get('roe_ytd_min')}%", f1(ry), ok(ry, lambda v: v >= cfg.get("roe_ytd_min", 10))),
        ("归母净利同比 ≥ 0", f1(s.get("np_yoy")), ok(s.get("np_yoy"), lambda v: v >= 0)),
        ("营收同比 ≥ 0", f1(s.get("rev_yoy")), ok(s.get("rev_yoy"), lambda v: v >= 0)),
        (f"PE(TTM) 在 0~{pe_max}" + ("（高景气放宽）" if pe_max != cfg.get("pe_max") else ""), str(s.get("pe_ttm")),
         ok(s.get("pe_ttm"), lambda v: 0 < v <= pe_max)),
        (f"负债率 ≤ {cfg.get('debt_max')}%" + ("（金融业豁免）" if fin else ""), f1(s.get("debt_pct")),
         True if fin else ok(s.get("debt_pct"), lambda v: v <= cfg.get("debt_max", 70))),
        (f"机构覆盖 ≥ {cfg.get('min_orgs')} 家", f"{s.get('orgs')} 家" if s.get("orgs") is not None else "-",
         ok(s.get("orgs"), lambda v: v >= cfg.get("min_orgs", 3))),
    ]


def sleeve_detail(core):
    """每只持仓：类型、归属（长线 / 交易 / 待观察）、归属原因、长线条件逐项检查、复查提示。
    待观察 = 长线仓里归属待定的：触发逻辑复查，或本次没过长线条件、只因「上次已归长线仓」留着。"""
    cfg, stocks, out = core.get("params") or {}, core.get("stocks") or {}, {}
    for c, v in (core.get("sleeves") or {}).items():
        s = stocks.get(c) or {}
        why = v.get("why") or ""
        head, _, ind = why.partition("；行业：")
        review = [x for x in (s.get("review") or []) if x]
        pending = v.get("sleeve") == "core" and (bool(review) or "本次未" in head)
        if "force" in head:
            typ = "固定归属"
        elif s.get("kind") == "etf":
            typ = "ETF · " + (s.get("tracking") or s.get("val_index") or "")
        elif "港股" in head or "非个股" in head:
            typ = "港股 / 非个股（不适用财报估值）"
        else:
            typ = "A 股个股" + (" · " + s["industry"] if s.get("industry") else "")
        tier = {"hot": "高景气", "neutral": "中性", "cold": "低景气"}.get(s.get("industry_tier"))
        group = "watch" if pending else v.get("sleeve") or "trade"
        out[c] = {"sleeve": v.get("sleeve"), "group": group, "group_label": GROUP_LABEL.get(group, group),
                  "type": typ, "why": head, "industry_note": ind, "tier": tier,
                  "checks": [{"k": k, "v": val, "ok": p} for k, val, p in _checks(s, cfg)],
                  "review": review, "screen_ok": s.get("screen_ok"),
                  "zone": s.get("zone"), "target": s.get("target"), "upside_pct": s.get("upside_pct"),
                  "action": s.get("action"), "buy_block": s.get("buy_block") or s.get("entry_block"),
                  "sell_block": s.get("sell_block")}
    return out


def cand_detail(core, c, row):
    """候选区（复查建议表 who=候选）的一只：为什么在候选区、长线条件逐项、估值分区与系统动作。"""
    cfg, s = core.get("params") or {}, (core.get("stocks") or {}).get(c) or {}
    etf = s.get("kind") == "etf"
    pol = row.get("policy")
    return {"sleeve": None, "group": "cand", "group_label": "候选",
            "type": ("ETF · " + (s.get("tracking") or s.get("val_index") or "")) if etf
            else "A 股个股" + (" · " + s["industry"] if s.get("industry") else ""),
            "why": row.get("advice") or "", "industry_note": pol if pol and pol != "-" else "",
            "tier": {"hot": "高景气", "neutral": "中性", "cold": "低景气"}.get(s.get("industry_tier")),
            "checks": [{"k": k, "v": val, "ok": p} for k, val, p in _checks(s, cfg)],
            "review": [x for x in (s.get("review") or []) if x], "screen_ok": s.get("screen_ok"),
            "zone": s.get("zone"), "target": s.get("target"), "upside_pct": s.get("upside_pct"),
            "action": s.get("action"), "buy_block": s.get("buy_block") or s.get("entry_block"),
            "sell_block": s.get("sell_block"), "policy_pts": row.get("pp"), "industry_score": row.get("score")}


def load_cands(core, watch, klines):
    """候选区股票 → 与持仓同结构的个股详情对象（行情取自选快照，资料/公告/K 线同持仓）。"""
    if not core:
        return []
    wmap = {re.sub(r"\D", "", w["code"]): w for w in watch}
    out = []
    for r in core.get("advice") or []:
        if r.get("who") != "候选":
            continue
        w = wmap.get(re.sub(r"\D", "", r["code"])) or {}
        c = w.get("code") or r["code"]
        snap = dict(w.get("snap") or {})
        if not snap.get("tech") and w.get("tech"):
            snap["tech"] = w["tech"]
        key = archive.file_key(c)
        out.append({"code": c, "name": r.get("name") or w.get("name"), "key": key, "tencent": normalize(c)["tencent"],
                    "cand": True, "manual": bool(r.get("manual")), "pending": bool(r.get("pending")),
                    "type": "自选 · 候选区" + ("（手工）" if r.get("manual") else ""), "currency": "CNY", "shares": None, "available": None,
                    "cost": None, "stance": w.get("focus") or "", "source": w.get("source"), "added": w.get("added"),
                    "industry": w.get("industry") or r.get("industry"), "snap": snap or None, "premium": None,
                    "profile_md": _read(os.path.join(archive.PROFILE_DIR, f"{key}.md")),
                    "announcements": archive.read_announcements(c, 90), "kline": klines.get(c, [])})
    return out


def _trade_ctx():
    """交易理由用：每只标的 ATR20%（rules_auto.json，calibrate.py 生成）+ 交易仓规则（rules_params.json sleeves.trade）。"""
    ctx = {"atr": {}, "median_atr": None, "min_move_pct": 3.0, "hold_days": 5}
    try:
        with open(data_path("rules_auto.json"), encoding="utf-8") as f:
            a = json.load(f)
        ctx["atr"] = {re.sub(r"\D", "", k).lstrip("0"): v for k, v in (a.get("atr") or {}).items()}
        ctx["median_atr"] = a.get("median_atr")
    except (OSError, ValueError):
        pass
    try:
        with open(data_path("rules_params.json"), encoding="utf-8") as f:
            t = (json.load(f).get("sleeves") or {}).get("trade") or {}
        ctx["min_move_pct"] = t.get("min_move_pct", 3.0)
        ctx["hold_days"] = t.get("hold_days", 5)
    except (OSError, ValueError):
        pass
    return ctx


def _safe_detail(core):
    try:
        out, ctx = sleeve_detail(core), _trade_ctx()
        stocks = core.get("stocks") or {}
        for c, d in out.items():
            s = stocks.get(c) or {}
            if s.get("kind") == "etf":
                e = ((core.get("policy") or {}).get("etf_industry") or {}).get(c) or {}
                s = dict(s, policy_pts=e.get("policy_pts"), industry_score=e.get("score"), industry_tier=e.get("tier"))
                d["tier"] = d.get("tier") or {"hot": "高景气", "neutral": "中性", "cold": "低景气"}.get(e.get("tier"))
                d["etf_industry"] = e.get("industry") or e.get("name")
            d.update(atr=ctx["atr"].get(re.sub(r"\D", "", c).lstrip("0")), median_atr=ctx["median_atr"],
                     min_move_pct=ctx["min_move_pct"], hold_days=ctx["hold_days"],
                     policy_pts=s.get("policy_pts"), industry_score=s.get("industry_score"))
        return out
    except Exception as e:  # noqa: BLE001
        core.setdefault("errors", []).append(f"持仓归属明细生成失败：{e}")
        return {}


def load_core():
    """长线仓复查结果 + 政策信号（只读 core_auto.json，不联网）。没有文件时返回 None，页面显示提示。"""
    path = data_path("core_auto.json")
    try:
        with open(path, encoding="utf-8") as f:
            core = json.load(f)
    except (OSError, ValueError):
        return None
    try:
        from fw import cands as MC
        from fw.engine import core_value as cv
        manual = MC.rows()
        mset = {w["code"] for w in manual}
        rows = [{k: v for k, v in r.items() if not k.startswith("_")} for r in cv.advice_rows(core, mset)]
        # 名单里上次复查之后才加入的：先列出来，估值和长线条件等下次复查
        seen = {re.sub(r"\D", "", r["code"]) for r in rows}
        held_now = {re.sub(r"\D", "", h["code"]) for h in holdings()}
        for w in manual:
            if w["code"] not in seen and w["code"] not in held_now:
                rows.append({"code": w["code"], "name": w["name"], "who": "候选", "manual": True, "pending": True,
                             "industry": w["industry"] or "-", "heat": "-", "tier": "-", "price": None, "target": None,
                             "upside": None, "zone": "待复查", "action": "无", "policy": "-",
                             "advice": f"待复查：{w['added']} 手工加入，下次长线复查后给出估值与长线条件检查"})
        etfi = (core.get("policy") or {}).get("etf_industry") or {}
        for r in rows:   # 数值字段：排序 / 筛选 / 实时重算空间用
            s = (core.get("stocks") or {}).get(r["code"]) or {}
            e = etfi.get(r["code"]) or {}
            r.update(held=bool(s.get("held")) or r["who"].startswith("持仓"), kind=s.get("kind"), zone_key=s.get("zone"),
                     pp=(e.get("policy_pts") if s.get("kind") == "etf" else s.get("policy_pts")) or 0,
                     score=e.get("score") if s.get("kind") == "etf" else s.get("industry_score"),
                     tier_key=e.get("tier") if s.get("kind") == "etf" else s.get("industry_tier"),
                     tier_base_key=e.get("tier_base") if s.get("kind") == "etf" else s.get("industry_tier_base"),
                     qty=s.get("qty"), cost=s.get("cost"))
        sleeve = {c: r.get("sleeve") for c, r in (core.get("stocks") or {}).items()}
        sleeve.update({c: v.get("sleeve") for c, v in (core.get("sleeves") or {}).items()})
    except Exception as e:  # noqa: BLE001
        rows, sleeve = [], {}
        core.setdefault("errors", []).append(f"个股建议表生成失败：{e}")
    detail = _safe_detail(core)
    for r in rows:
        if r.get("who") == "候选" and r["code"] not in detail:
            try:
                detail[r["code"]] = ({"sleeve": None, "group": "cand", "group_label": "候选", "type": "A 股个股",
                                      "why": r["advice"], "checks": [], "review": [], "manual": True, "pending": True}
                                     if r.get("pending") else dict(cand_detail(core, r["code"], r), manual=bool(r.get("manual"))))
            except Exception as e:  # noqa: BLE001
                core.setdefault("errors", []).append(f"候选 {r['code']} 明细生成失败：{e}")
    pol = core.get("policy") or {}
    involved = set((core.get("industry") or {}).get("involved") or [])
    inds = [dict(v, name=k) for k, v in (pol.get("industries") or {}).items() if v.get("policy_pts") or k in involved]
    inds.sort(key=lambda x: -(x.get("policy_pts") or 0))
    reports = sorted(glob.glob(data_dir("research", "policy", "*_政策信号报告.md")))
    rep = {"name": os.path.relpath(reports[-1], ROOT), "md": _read(reports[-1])} if reports else None
    return {"asof": core.get("asof"), "generated_at": core.get("generated_at"), "summary": core.get("summary") or {},
            "advice": rows, "sleeve": sleeve, "detail": detail, "errors": (core.get("errors") or [])[:10],
            "policy": {"enabled": pol.get("enabled"), "asof": pol.get("asof"), "active": pol.get("active") or [],
                       "industries": inds, "stocks": pol.get("stocks") or {}, "params": pol.get("params") or {}},
            "industry_span": (core.get("industry") or {}).get("span"), "report": rep}


def load_sleeves():
    """两仓归属与额度：归属以执行计划（data/portfolio/holding_horizon.json）为准；额度比例取最近一次盘前 compute/sleeves.json，
    缺失时读 rules_params.json 的 sleeves.*.budget_frac。市值、剩余额度由页面按实时价计算。"""
    from fw import plans as PL
    out = {"plans": {}, "frac": {}, "asof": None}
    try:
        out["plans"] = {c: {"sleeve": p.get("sleeve"), "status": p.get("status")}
                        for c, p in (PL.load().get("plans") or {}).items() if p.get("sleeve") in ("core", "trade")}
    except Exception:  # noqa: BLE001
        pass
    files = sorted(glob.glob(os.path.join(ROOT, "data", "daily", "*", "compute", "sleeves.json")))
    if files:
        doc = json.load(open(files[-1], encoding="utf-8"))
        out["asof"] = doc.get("trade_date")
        out["frac"] = {k: (doc.get("data") or {}).get(k, {}).get("budget_frac") for k in ("core", "trade")}
    if not all(out["frac"].get(k) for k in ("core", "trade")):
        sl = (st_params() or {}).get("sleeves") or {}
        out["frac"] = {k: (sl.get(k) or {}).get("budget_frac") for k in ("core", "trade")}
    return out


def st_params():
    from fw.engine import signal_store as st
    return st.load_params()


def portfolio():
    hs = holdings()
    codes = [h["code"] for h in hs]
    snap = load_snapshot()
    pos_map = {p["code"]: p for p in snap.get("positions") or []}
    prem = {e["code"]: e for e in snap.get("etf_premium") or [] if isinstance(e, dict) and e.get("code")}
    core = load_core()
    watch = load_watch(snap, set(codes))
    wmap = {re.sub(r"\D", "", w["code"]): w["code"] for w in watch}
    cand_codes = [wmap.get(re.sub(r"\D", "", r["code"]), r["code"]) for r in (core or {}).get("advice") or []
                  if r.get("who") == "候选"]
    klines = load_klines(codes + [c for c in cand_codes if c not in codes])
    ths = th.summaries(codes)
    cmd = commodity.load_cache()
    stocks = []
    for h in hs:
        c, key = h["code"], archive.file_key(h["code"])
        stocks.append({
            **h, "key": key, "tencent": normalize(c)["tencent"],
            "snap": pos_map.get(c), "premium": prem.get(c),
            "profile_md": _read(os.path.join(archive.PROFILE_DIR, f"{key}.md")),
            "announcements": archive.read_announcements(c, 90),
            "kline": klines.get(c, []), "thesis": ths.get(c),
            "commodity": [cmd[i] for i in (ths.get(c) or {}).get("commodities") or [] if i in cmd],
        })
    try:
        from fw.engine import signals_engine as se
        pulse = se.classify_pulse(snap, st_params())
    except Exception as e:  # noqa: BLE001
        pulse = {"level": "none", "label": f"计算失败：{e}", "reasons": []}
    if snap.get("market_pulse"):
        pulse["etfs"] = [{k: e.get(k) for k in ("code", "name", "group", "vol_ratio", "pct", "ret_15m")}
                         for e in snap["market_pulse"].get("etfs") or []]
    pulse["shares"] = load_shares(snap)
    pulse["news"] = [{"time": n.get("time"), "text": n.get("text"), "keywords": n.get("keywords")}
                     for n in (snap.get("policy_news") or [])[:8]]
    return {
        "account": account(), "hkd_cny": hkd_rate() or 0.85,
        "snapshot_at": snap.get("generated_at"), "snapshot_mode": snap.get("mode"),
        "snapshot_errors": snap.get("errors") or [], "market": snap.get("market"),
        "indices": snap.get("indices") or [], "connect_flow": snap.get("connect_flow"),
        "sector_flows": snap.get("sector_flows") or _sector_flows_fallback(),
        "stocks": stocks, "cands": load_cands(core, watch, klines), "pulse": pulse, "sleeves": load_sleeves(),
        "advices": load_advices(),
    }


def load_advices():
    """当天个股可操作建议 + 已读（fw.advices）；出错不影响总览其他部分。"""
    from fw import advices
    try:
        return advices.rows()
    except Exception as e:  # noqa: BLE001
        return {"date": datetime.date.today().isoformat(), "items": [], "unread": 0, "read": 0,
                "error": f"读取个股建议失败：{type(e).__name__}: {e}"}


def _sector_flows_fallback():
    from fw.sources import sector_flow as SF
    return SF.cached_summary()


def watch_view():
    return {"watch": load_watch(load_snapshot(), {h["code"] for h in holdings()})}


def core_view():
    return {"core": load_core()}


def logs_view():
    logs, alerts = load_logs()
    return {"logs": logs, "alerts": alerts}


def operations_view():
    return {"operations": load_operations()}


SECTIONS = {"portfolio": portfolio, "watch": watch_view, "core": core_view, "logs": logs_view, "operations": operations_view}


def section(name: str) -> dict:
    return SECTIONS[name]()


def load_shares(snap):
    """宽基 ETF 份额（上一交易日净申购）。盘中快照没有，取最近一次盘前快照（4 天内）；只展示，不改变盘中等级。"""
    sh = (snap.get("market_pulse") or {}).get("shares")
    if not sh:
        try:
            with open(os.path.join(CACHE_DIR, "snapshot_premarket.json"), encoding="utf-8") as f:
                pre = json.load(f)
            age = datetime.datetime.now() - datetime.datetime.strptime(str(pre.get("generated_at"))[:10], "%Y-%m-%d")
            if age.days <= 4:
                sh = (pre.get("market_pulse") or {}).get("shares")
        except (OSError, ValueError):
            sh = None
    if not sh or not sh.get("groups"):
        return None
    try:
        from fw.engine import signals_engine as se
        r = se.classify_pulse({"market_pulse": {"shares": sh}}, st_params())
    except Exception:  # noqa: BLE001
        return None
    return {"date": sh.get("date"), "level": r.get("level"), "label": r.get("label"),
            "groups": r.get("shares_groups") or {}, "hs300_yi": r.get("shares_hs300_yi"),
            "cum": r.get("shares_hs300_cum_pct"), "days": r.get("shares_days"),
            "history": sh.get("history") or []}
