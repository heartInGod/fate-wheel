"""分行业资金变化（新浪板块资金；东财 push2 被拦截，不可用）。

数据：
  realtime(kind)   当日板块资金：新浪 48 个行业（industry）/ 概念（concept），盘中是截至当前的累计，开盘前是上一交易日
  history(cat)     单个板块逐日资金（近 30 个交易日），按天缓存 cache/sector_flow/<板块>.json，一天只拉一次
  summary()        全部行业 + signals/sector_groups.json 的关注分组 → 当日 / 近 5 日 / 前 5 日 / 近 20 日净流入、
                   连续流入流出天数、资金状态（加速流入 / 持续流入 / 由出转入 / 由入转出 / 持续流出 / 加速流出）、5 日排名及一周前排名
口径：新浪「净流入」（netamount，流入额 − 流出额），单位亿元；当日在盘中用实时值、收盘后由历史补齐。
新浪行业分得较粗（如半导体在「电子器件」「电子信息」里），与东财二级行业不是一套名称；关注分组在 sector_groups.json 里归并。
"""
from __future__ import annotations

import datetime as dt
import os
from concurrent.futures import ThreadPoolExecutor

from fw import common as C
from fw.sources._http import http_json, to_float
from fw.sources.capital import SINA_MF

CACHE_DIR = os.path.join(C.ROOT, "cache", "sector_flow")
GROUPS_PATH = os.path.join(C.ROOT, "signals", "sector_groups.json")
FENLEI = {"industry": 0, "concept": 1}


def _yi(v):
    v = to_float(v)
    return None if v is None else round(v / 1e8, 2)


def realtime(kind="industry") -> dict:
    rows = http_json(SINA_MF + "MoneyFlow.ssl_bkzj_bk", params={"page": 1, "num": 500, "sort": "netamount", "asc": 0,
                                                              "fenlei": FENLEI[kind]}, retries=1) or []
    return {r["name"]: {"category": r.get("category"), "net_yi": _yi(r.get("netamount")),
                        "ratio_pct": None if to_float(r.get("ratioamount")) is None else round(to_float(r["ratioamount"]) * 100, 2),
                        "pct": None if to_float(r.get("avg_changeratio")) is None else round(to_float(r["avg_changeratio"]) * 100, 2),
                        "leader": r.get("ts_name")}
            for r in rows if r.get("name")}


def history(category: str, today: str | None = None) -> list[dict]:
    """逐日净流入（升序）。当天已拉过就读缓存。"""
    today = today or C.today_str()
    os.makedirs(CACHE_DIR, exist_ok=True)
    path = os.path.join(CACHE_DIR, f"{category}.json")
    doc = C.load_json(path, {}) or {}
    if doc.get("fetched") == today and doc.get("rows"):
        return doc["rows"]
    rows = http_json(SINA_MF + "MoneyFlow.ssl_bkzj_zjlrqs", params={"page": 1, "num": 30, "sort": "opendate", "asc": 0,
                                                                   "bankuai": category}, retries=1) or []
    out = sorted(({"date": r["opendate"], "net_yi": _yi(r.get("netamount")), "main_yi": _yi(r.get("r0_net")),
                   "ratio_pct": None if to_float(r.get("ratioamount")) is None else round(to_float(r["ratioamount"]) * 100, 2),
                   "pct": None if to_float(r.get("avg_changeratio")) is None else round(to_float(r["avg_changeratio"]) * 100, 2)}
                  for r in rows if r.get("opendate")), key=lambda x: x["date"])
    if out:
        C.write_json_atomic(path, {"fetched": today, "category": category, "rows": out})
    return out or doc.get("rows") or []


def groups_cfg() -> list[dict]:
    return (C.load_json(GROUPS_PATH, {}) or {}).get("groups") or []


def _trading_today(now: dt.datetime) -> bool:
    if now.weekday() >= 5:
        return False
    hol = C.load_json(os.path.join(C.CONFIG_DIR, "holidays.json"), {}) or {}
    return now.date().isoformat() not in set(hol.get("closed") or [])


def _series(hist: list[dict], rt: dict | None, today: str, use_rt: bool) -> list[tuple[str, float]]:
    s = [(r["date"], r["net_yi"]) for r in hist if r.get("net_yi") is not None and r["date"] < today]
    tail = [r for r in hist if r["date"] == today and r.get("net_yi") is not None]
    if tail:
        s.append((today, tail[-1]["net_yi"]))
    elif use_rt and rt and rt.get("net_yi") is not None:
        s.append((today, rt["net_yi"]))
    return s


STATES_POS = ("加速流入", "持续流入", "由出转入")


def metrics(series: list[tuple[str, float]]) -> dict | None:
    if len(series) < 6:
        return None
    v = [x for _, x in series]
    s5, p5 = round(sum(v[-5:]), 2), round(sum(v[-10:-5]), 2)
    s20 = round(sum(v[-20:]), 2)
    streak, sign = 0, (v[-1] > 0) - (v[-1] < 0)
    for x in reversed(v):
        if sign and ((x > 0) - (x < 0)) == sign:
            streak += 1
        else:
            break
    if s5 > 0 >= p5:
        state = "由出转入"
    elif s5 < 0 <= p5:
        state = "由入转出"
    elif s5 > 0:
        state = "加速流入" if s5 > p5 * 1.3 else "持续流入"
    else:
        state = "加速流出" if s5 < p5 * 1.3 else "持续流出"
    return {"date": series[-1][0], "today_yi": round(v[-1], 2), "s5_yi": s5, "p5_yi": p5, "s20_yi": s20,
            "streak": streak * (1 if sign >= 0 else -1), "state": state, "s5_week_ago": round(sum(v[-10:-5]), 2),
            "daily": [[d, round(x, 2)] for d, x in series[-10:]]}


def _sum_series(parts: list[list[tuple[str, float]]]) -> list[tuple[str, float]]:
    dates = sorted(set.intersection(*[{d for d, _ in p} for p in parts])) if parts else []
    maps = [dict(p) for p in parts]
    return [(d, sum(m[d] for m in maps)) for d in dates]


def summary(now: dt.datetime | None = None, workers: int = 4) -> dict:
    """全部行业 + 关注分组的资金变化。任何一个板块取不到只记 errors，不中断。"""
    now = now or C.now()
    today = now.date().isoformat()
    use_rt = _trading_today(now) and now.time() >= dt.time(9, 30)
    errors = []
    rts = {}
    groups = groups_cfg()
    kinds = {"industry"} | {"concept" for g in groups if g.get("concepts")}
    for k in kinds:
        try:
            rts[k] = realtime(k)
        except Exception as e:  # noqa: BLE001
            errors.append(f"{k} 实时板块资金接口不可用：{str(e)[:80]}")
            rts[k] = {}
    need = [("industry", n) for n in rts.get("industry") or {}]
    need += [("concept", n) for g in groups for n in g.get("concepts") or [] if n in (rts.get("concept") or {})]
    need = list(dict.fromkeys(need))

    def one(kn):
        k, n = kn
        try:
            return kn, history(rts[k][n]["category"], today)
        except Exception as e:  # noqa: BLE001
            errors.append(f"{n} 历史资金接口不可用：{str(e)[:60]}")
            return kn, []
    with ThreadPoolExecutor(max_workers=workers) as ex:
        hist = dict(ex.map(one, need))
    series = {kn: _series(hist.get(kn) or [], rts[kn[0]].get(kn[1]), today, use_rt) for kn in need}

    inds = []
    for (k, n), s in series.items():
        if k != "industry":
            continue
        m = metrics(s)
        if m:
            rt = rts["industry"].get(n) or {}
            inds.append({"name": n, **m, "ratio_pct": rt.get("ratio_pct") if use_rt else None, "pct": rt.get("pct") if use_rt else None,
                         "leader": rt.get("leader") if use_rt else None})
    for key, rk in (("s5_yi", "rank5"), ("s5_week_ago", "rank5_week_ago")):
        for i, x in enumerate(sorted(inds, key=lambda x: -x[key]), 1):
            x[rk] = i
    out_groups = []
    for g in groups:
        members = [("industry", n) for n in g.get("industries") or []] + [("concept", n) for n in g.get("concepts") or []]
        miss = [n for kn in members for n in [kn[1]] if not series.get(kn)]
        if miss:
            errors.append(f"分组 {g['name']}：找不到板块 {'、'.join(miss)}")
        parts = [series[kn] for kn in members if series.get(kn)]
        m = metrics(_sum_series(parts)) if parts else None
        if m:
            out_groups.append({"name": g["name"], "members": [kn[1] for kn in members if series.get(kn)], **m})
    inds.sort(key=lambda x: -x["s5_yi"])
    turning = [x["name"] for x in inds if x["state"] in ("由出转入", "由入转出")]
    return {"as_of": now.isoformat(timespec="seconds"), "date": (inds[0]["date"] if inds else None), "live": use_rt,
            "unit": "亿元", "source": "sina", "groups": out_groups, "industries": inds,
            "top_in": [x["name"] for x in inds[:5]], "top_out": [x["name"] for x in inds[::-1][:5]], "turning": turning,
            "errors": errors}


_MEMO = {"at": 0.0, "doc": None}


def cached_summary(ttl: int = 600) -> dict | None:
    """进程内缓存（控制台兜底用：快照里没有 sector_flows 时）。"""
    import time
    if _MEMO["doc"] is None or time.time() - _MEMO["at"] > ttl:
        try:
            _MEMO.update(doc=summary(), at=time.time())
        except Exception:  # noqa: BLE001
            _MEMO.update(at=time.time())
    return _MEMO["doc"]


def group_line(g: dict) -> str:
    """一句话：电子与半导体 今日 +88.0 亿，近 5 日 +210.3 亿（前 5 日 -30.1 亿，由出转入），20 日 +350 亿，连续流入 3 日。"""
    st = g.get("streak") or 0
    return (f"{g['name']} 今日 {g['today_yi']:+.1f} 亿，近 5 日 {g['s5_yi']:+.1f} 亿（前 5 日 {g['p5_yi']:+.1f} 亿，{g['state']}），"
            f"20 日 {g['s20_yi']:+.1f} 亿，连续{'流入' if st > 0 else '流出'} {abs(st)} 日")
