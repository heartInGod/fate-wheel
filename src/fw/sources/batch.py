"""批量取数（watchlist_selection_design.md 第 4.1 节）。单只失败只记 errors，不影响其他。

kline_batch          日 K：本地缓存够新就不联网；否则腾讯 / 东财 push2his 交替作主源（两站各自限速，总耗时约减半）
fund_flow_batch      近 N 日主力资金：新浪优先（东财 push2 当前被 WAF 拦截），失败回退东财
margin_batch         两融明细：东财 datacenter 按交易日整页拉取后按代码索引（比逐只快得多）
announcements_batch  包装 archive.sync_announcements + read_announcements
profile_batch        包装 archive.sync_profiles
index_window         主要指数近 N 日日 K（含成交量），给 market.index_trend_2m 用
"""
from __future__ import annotations

import datetime
from concurrent.futures import ThreadPoolExecutor

from . import archive, capital, quotes
from ._http import DataSourceError, http_json, normalize

INDEX_SET = {"sh000001": "上证指数", "sz399001": "深证成指", "sz399006": "创业板指", "sh000300": "沪深300"}


def _fresh(rows, end, count):
    return len(rows) >= count and rows and str(rows[-1].get("date", "")).replace("-", "")[:8] >= end


def _fetch_kline(code, count, adjust, prefer_em):
    if prefer_em:
        try:
            n = normalize(code)
            rows = quotes._em_kline(n["secid"], "day", count, adjust)[-int(count):]
            if adjust == "qfq":
                quotes._save_kline(code, rows)
            return rows
        except DataSourceError:
            pass
    return quotes.kline(code, "day", count, adjust)


def kline_batch(codes, count=60, adjust="qfq", end=None, workers=4):
    """→ {"rows": {code: rows}, "errors": {code: msg}, "from_cache": n}。end=YYYYMMDD：缓存最后一根 ≥ end 且根数够就用缓存。"""
    end = end or datetime.date.today().strftime("%Y%m%d")
    out, errs, hit = {}, {}, 0
    todo = []
    for c in codes:
        rows, _ = quotes.cached_kline(c)
        if adjust == "qfq" and _fresh(rows, end, count):
            out[c] = rows[-int(count):]
            hit += 1
        else:
            todo.append(c)

    def one(ic):
        i, c = ic
        try:
            return c, _fetch_kline(c, count, adjust, i % 2 == 1), None
        except Exception as e:  # noqa: BLE001
            return c, None, str(e)[:200]
    with ThreadPoolExecutor(max_workers=max(1, min(workers, 4))) as ex:
        for c, rows, e in ex.map(one, enumerate(todo)):
            if rows:
                out[c] = rows
            else:
                errs[c] = e or "无数据"
    return {"rows": out, "errors": errs, "from_cache": hit}


def fund_flow_batch(codes, days=10, workers=4):
    def one(c):
        try:
            return c, capital.sina_fund_flow_daily(c, days), None
        except DataSourceError as e1:
            try:
                return c, capital.em_fund_flow_daily(c, days), None
            except DataSourceError as e2:
                return c, None, f"新浪: {str(e1)[:80]}；东财: {str(e2)[:80]}"
    out, errs = {}, {}
    with ThreadPoolExecutor(max_workers=max(1, min(workers, 4))) as ex:
        for c, rows, e in ex.map(one, codes):
            if rows:
                out[c] = sorted(rows, key=lambda r: r.get("date") or "")
            else:
                errs[c] = e
    return {"rows": out, "errors": errs}


def margin_batch(codes, days=5, page_size=500):
    """近 days 个交易日的两融明细 → {"rows": {code: [由近到远]}, "errors": {...}, "dates": [...]}。"""
    want = {normalize(c)["code"] for c in codes}
    j = http_json("https://datacenter-web.eastmoney.com/api/data/v1/get", params={
        "reportName": "RPTA_WEB_RZRQ_GGMX", "columns": "DATE", "source": "WEB", "sortColumns": "DATE", "sortTypes": -1,
        "pageNumber": 1, "pageSize": 1, "filter": '(scode="600000")'})
    last = (((j.get("result") or {}).get("data")) or [{}])[0].get("DATE")
    if not last:
        raise DataSourceError("两融最近交易日不可得")
    jd = http_json("https://datacenter-web.eastmoney.com/api/data/v1/get", params={
        "reportName": "RPTA_WEB_RZRQ_GGMX", "columns": "DATE", "source": "WEB", "sortColumns": "DATE", "sortTypes": -1,
        "pageNumber": 1, "pageSize": int(days), "filter": '(scode="600000")'})
    dates = [r["DATE"][:10] for r in ((jd.get("result") or {}).get("data")) or []]
    out = {}
    for d in dates:
        page = 1
        while True:
            jj = http_json("https://datacenter-web.eastmoney.com/api/data/v1/get", params={
                "reportName": "RPTA_WEB_RZRQ_GGMX", "columns": "SCODE,DATE,RZYE,RZJME,RZMRE,RQYE", "source": "WEB",
                "sortColumns": "SCODE", "sortTypes": 1, "pageNumber": page, "pageSize": page_size, "filter": f"(DATE='{d}')"})
            res = jj.get("result") or {}
            for r in res.get("data") or []:
                c = str(r.get("SCODE"))
                if c in want:
                    out.setdefault(c, []).append({"date": d, "rz_balance": r.get("RZYE"), "rz_net": r.get("RZJME"),
                                                  "rz_buy": r.get("RZMRE"), "rq_balance": r.get("RQYE")})
            if page >= (res.get("pages") or 1):
                break
            page += 1
    return {"rows": out, "errors": {c: "不是两融标的或无数据" for c in want if c not in out}, "dates": dates}


def announcements_batch(codes, days=7):
    res = archive.sync_announcements(list(codes), min(days, 30))
    errs = {r["code"]: r.get("error") for r in res or [] if r.get("status") == "error"}
    return {"rows": {c: archive.read_announcements(c, days) for c in codes}, "errors": errs}


def profile_batch(codes):
    res = archive.sync_profiles(list(codes), False, 7)
    return {"rows": {r["code"]: r.get("status") for r in res or []},
            "errors": {r["code"]: r.get("error") for r in res or [] if r.get("status") == "error"}}


def index_window(days=40):
    out, errs = [], {}
    for sym, name in INDEX_SET.items():
        try:
            out.append({"symbol": sym, "name": name, "rows": quotes.kline(sym, "day", int(days) + 30)})
        except DataSourceError as e:
            errs[sym] = str(e)[:160]
    if not out:
        raise DataSourceError("指数日 K 全部失败：" + "；".join(errs.values()))
    return {"indices": out, "errors": errs}
