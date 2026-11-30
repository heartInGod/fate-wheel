"""全市场 A 股列表与候选池（watchlist_selection_design.md 第 4.1 节）。

all_a_shares()  东财 push2 clist → 失败回退新浪行情中心 hs_a → 都失败读 cache/universe/ 最近一次快照并标 stale=True
                （不用旧 watchlist 静默顶替）。行业：东财源自带；新浪源按新浪行业节点成分补齐（cache/universe/industry_map.json，7 天）。
screen_base()   数据可得性 / 规模过滤（ST、北交所、停牌、市值、成交额），只控制候选规模，不判断哪只值得买；
                上市天数与近 20 日涨幅需要日 K，在 fw.selection 里取到 K 线后再过滤。
by_industry() / by_concept()  板块名 → 成分股（新浪行业 / 概念节点），供 signals/universe.json 的自定义池。
"""
from __future__ import annotations

import datetime
import glob
import json
import math
import os

from fw.common import ROOT

from ._http import DataSourceError, http_get, http_json, to_float

CACHE_DIR = os.path.join(ROOT, "cache", "universe")
SINA = "https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/"
EM_FS = "m:0+t:6,m:0+t:80,m:1+t:2,m:1+t:23"
EM_FIELDS = "f12,f13,f14,f2,f3,f6,f8,f9,f20,f21,f23,f100"
INDUSTRY_MAP = os.path.join(CACHE_DIR, "industry_map.json")
INDUSTRY_MAX_AGE_DAYS = 7


def _em_page(pn, pz=100):
    j = http_json("https://push2.eastmoney.com/api/qt/clist/get", params={
        "pn": pn, "pz": pz, "po": 1, "np": 1, "fltt": 2, "invt": 2, "fid": "f12", "fs": EM_FS, "fields": EM_FIELDS},
        retries=0, timeout=15)
    d = j.get("data") or {}
    return d.get("total") or 0, d.get("diff") or []


def em_all():
    total, rows = _em_page(1)
    if not rows:
        raise DataSourceError("东财 clist 为空")
    for pn in range(2, math.ceil(total / 100) + 1):
        rows += _em_page(pn)[1]
    out = []
    for d in rows:
        code = str(d.get("f12") or "")
        if not code:
            continue
        mv, fmv = to_float(d.get("f20")), to_float(d.get("f21"))
        out.append({"code": code, "name": d.get("f14"), "market": "sh" if d.get("f13") == 1 else "sz",
                    "price": to_float(d.get("f2")), "pct": to_float(d.get("f3")), "turnover_rate": to_float(d.get("f8")),
                    "amount": to_float(d.get("f6")), "total_mv": mv, "float_mv": fmv, "pe_ttm": to_float(d.get("f9")),
                    "pb": to_float(d.get("f23")), "industry": d.get("f100") if d.get("f100") not in ("-", "") else None})
    return out


def _sina_node(node, num=100):
    cnt = http_get(SINA + "Market_Center.getHQNodeStockCount", params={"node": node}, retries=1).strip().strip('"')
    total = int(cnt or 0)
    rows = []
    for page in range(1, math.ceil(total / num) + 1):
        txt = http_get(SINA + "Market_Center.getHQNodeData", params={
            "page": page, "num": num, "sort": "symbol", "asc": 1, "node": node, "_s_r_a": "page"}, encoding="gbk", retries=1)
        rows += json.loads(txt) if txt.strip().startswith("[") else []
    return rows


def sina_all(include_bj=False):
    out = []
    for r in _sina_node("hs_a"):
        sym = str(r.get("symbol") or "")
        if sym.startswith("bj") and not include_bj:
            continue
        mv, fmv = to_float(r.get("mktcap")), to_float(r.get("nmc"))
        out.append({"code": str(r.get("code")), "name": r.get("name"), "market": sym[:2],
                    "price": to_float(r.get("trade")), "pct": to_float(r.get("changepercent")),
                    "turnover_rate": to_float(r.get("turnoverratio")), "amount": to_float(r.get("amount")),
                    "total_mv": mv * 1e4 if mv is not None else None, "float_mv": fmv * 1e4 if fmv is not None else None,
                    "pe_ttm": to_float(r.get("per")), "pb": to_float(r.get("pb")), "industry": None})
    if not out:
        raise DataSourceError("新浪 hs_a 为空")
    return out


def industry_nodes(kind="industry"):
    """新浪行业 / 概念节点列表 [{code: new_xxx, name}]（借板块资金榜接口，一次取全）。"""
    from .capital import SINA_MF
    fen = {"industry": 0, "concept": 1}[kind]
    rows = http_json(SINA_MF + "MoneyFlow.ssl_bkzj_bk", params={"page": 1, "num": 500, "sort": "netamount", "asc": 0,
                                                                  "fenlei": fen}) or []
    return [{"code": r.get("category"), "name": r.get("name")} for r in rows if r.get("category")]


def industry_map(force=False) -> dict:
    """code → 新浪行业名；缓存 7 天。"""
    if not force and os.path.exists(INDUSTRY_MAP):
        try:
            with open(INDUSTRY_MAP, encoding="utf-8") as f:
                j = json.load(f)
            age = (datetime.date.today() - datetime.date.fromisoformat(j["date"])).days
            if age <= INDUSTRY_MAX_AGE_DAYS and j.get("map"):
                return j["map"]
        except (OSError, ValueError, KeyError):
            pass
    m = {}
    for n in industry_nodes("industry"):
        try:
            for r in _sina_node(n["code"]):
                m.setdefault(str(r.get("code")), n["name"])
        except DataSourceError:
            continue
    if m:
        _write(INDUSTRY_MAP, {"date": datetime.date.today().isoformat(), "map": m})
    return m


def _write(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False)
    os.replace(tmp, path)


def latest_snapshot():
    files = sorted(f for f in glob.glob(os.path.join(CACHE_DIR, "????-??-??.json")))
    if not files:
        return None
    with open(files[-1], encoding="utf-8") as f:
        return json.load(f)


def all_a_shares(include_etf=False, as_of=None):
    """全部 A 股 → {source, stale, as_of, rows[{code,name,market,price,pct,turnover_rate,amount(元),total_mv(元),float_mv,pe_ttm,pb,industry}], errors}。"""
    as_of = as_of or datetime.date.today().isoformat()
    errors = []
    rows, source = None, None
    for name, fn in (("eastmoney", em_all), ("sina", sina_all)):
        try:
            rows, source = fn(), name
            break
        except DataSourceError as e:
            errors.append(f"{name}: {str(e)[:160]}")
    if rows is None:
        snap = latest_snapshot()
        if not snap:
            raise DataSourceError("全市场列表两源均失败且没有本地快照：" + "；".join(errors))
        return {**snap, "stale": True, "errors": errors + [f"使用 {snap.get('as_of')} 的快照"]}
    if any(r.get("industry") is None for r in rows):
        try:
            im = industry_map()
            for r in rows:
                r["industry"] = r.get("industry") or im.get(r["code"])
        except DataSourceError as e:
            errors.append(f"industry_map: {str(e)[:120]}")
    doc = {"source": source, "stale": False, "as_of": as_of, "count": len(rows), "rows": rows, "errors": errors}
    _write(os.path.join(CACHE_DIR, f"{as_of}.json"), doc)
    return doc


def screen_base(rows, rules):
    """数据可得性 / 规模过滤 → {candidates, rejected[{code, reason}]}。"""
    cands, rej = [], []
    mv_min = (rules.get("min_total_mv_yi") or 0) * 1e8
    amt_min = (rules.get("min_amount_wan") or 0) * 1e4
    for r in rows:
        name = str(r.get("name") or "")
        why = None
        if rules.get("exclude_st", True) and ("ST" in name.upper() or "退" in name):
            why = "ST / 退市整理"
        elif rules.get("exclude_bj", True) and (str(r.get("market")) == "bj" or str(r["code"]).startswith(("8", "4", "92"))):
            why = "北交所"
        elif rules.get("require_trading", True) and not ((r.get("price") or 0) > 0 and (r.get("amount") or 0) > 0):
            why = "停牌或无成交"
        elif mv_min and (r.get("total_mv") or 0) < mv_min:
            why = f"总市值 < {rules['min_total_mv_yi']} 亿"
        elif amt_min and (r.get("amount") or 0) < amt_min:
            why = f"成交额 < {rules['min_amount_wan']} 万"
        if why:
            rej.append({"code": r["code"], "reason": why})
        else:
            cands.append(r)
    return {"candidates": cands, "rejected": rej}


def _node_by_name(kind, name):
    for n in industry_nodes(kind):
        if n["name"] == name:
            return n["code"]
    raise DataSourceError(f"新浪没有名为「{name}」的{'行业' if kind == 'industry' else '概念'}板块")


def by_industry(name):
    return [{"code": str(r.get("code")), "name": r.get("name")} for r in _sina_node(_node_by_name("industry", name))]


def by_concept(name):
    return [{"code": str(r.get("code")), "name": r.get("name")} for r in _sina_node(_node_by_name("concept", name))]
