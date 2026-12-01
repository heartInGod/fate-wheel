"""实时盯盘：盘中采样 → 派生指标 → 规则（领先上涨 / 持仓风险 / 大盘）→ 确认与冷却 → 是否插入一次盘中分析。

设计见 docs/refactor/realtime_monitor_design.md；阈值在 config/monitor.json（人维护，每次采样重新读取）。

- sample() / sample_market()：联网采样（在 daemon 线程池里跑，不经过 net 闸；站点节奏由 _http 统一控制）。
- Detector：纯计算，不联网不写库。按「已交易分钟」回看窗口（跨午休连续），规则连续 confirm 次成立才出事件，
  同一标的同一规则 cooldown_min 内不重复。
- Monitor：一个交易日的状态（样本窗口、待处理事件、上次分析基线、当日信号分析次数），由 fw-daemon 持有；
  后台重启时从当天 samples.jsonl 与 monitor_events 恢复（不重放事件）。
- should_fire()：拉起策略（最小间隔、临近固定时点并入、每日上限、正在运行时等待、暂停时不拉起）。
- evaluate()：收盘后回填每条事件之后 30 分钟与收盘的涨跌，用来校准阈值。

命令行：fw monitor once [--market] | status [--date D] | eval [--date D] | check
"""
from __future__ import annotations

import datetime as dt
import json
import os
import sys
from collections import deque
from dataclasses import dataclass, field

from fw import common as C

CFG_PATH = os.path.join(C.CONFIG_DIR, "monitor.json")
SAMPLES_REL = "monitor/samples.jsonl"
KEEP_MIN = 45                 # 每只标的保留最近多少「已交易分钟」的样本
MARKET = "market"             # 大盘资金 / 宽度事件的 code

LABELS = {"accumulation": "价稳资金进（吸筹）", "volume_ignition": "放量启动", "breakout": "带量突破",
          "support_rebound": "回踩支撑企稳", "persistent_inflow": "资金持续流入", "breakdown": "带量破位",
          "distribution": "主力出逃", "plunge": "急跌", "drift": "较上次分析偏移", "limit_near": "逼近涨跌停",
          "index_speed": "指数急动", "index_drift": "指数较上次分析偏移", "market_flow_turn": "两市主力资金拐点",
          "breadth_shift": "涨跌家数突变"}
STOCK_RULES = ("accumulation", "volume_ignition", "breakout", "support_rebound", "persistent_inflow", "breakdown",
               "distribution", "plunge", "drift", "limit_near")
INDEX_RULES = ("index_speed", "index_drift")
MARKET_RULES = ("market_flow_turn", "breadth_shift")
SIDES = ("buy", "sell", "both")
SCOPES = {**{r: ("all", "held") for r in STOCK_RULES}, **{r: ("market",) for r in INDEX_RULES + MARKET_RULES}}


def _log():
    from fw.util import logroll
    return logroll.logger("monitor")


# ================================================================ 配置

def _hm(s: str) -> dt.time:
    h, m = str(s).split(":")
    return dt.time(int(h), int(m))


def validate(doc: dict) -> dict:
    """写错直接报错（控制台保存时也调用）。"""
    if not isinstance(doc, dict):
        raise ValueError("monitor.json 应为对象")
    if not isinstance(doc.get("enabled"), bool):
        raise ValueError("enabled 应为 true / false")
    for k, lo in (("interval_s", 15), ("market_interval_s", 60)):
        if not isinstance(doc.get(k), int) or doc[k] < lo:
            raise ValueError(f"{k} 应为 ≥ {lo} 的整数（秒）")
    for k in ("sample_windows", "trigger_windows"):
        wins = doc.get(k)
        if not isinstance(wins, list) or not wins:
            raise ValueError(f"{k} 应为 [[\"HH:MM\", \"HH:MM\"], ...]")
        for w in wins:
            try:
                a, b = _hm(w[0]), _hm(w[1])
            except Exception as e:  # noqa: BLE001
                raise ValueError(f"{k} 时间写错：{w}（{e}）") from None
            if a >= b:
                raise ValueError(f"{k} 起点应早于终点：{w}")
    pol = doc.get("policy") or {}
    for k in ("min_gap_min", "merge_before_min", "max_per_day", "confirm", "cooldown_min"):
        if not isinstance(pol.get(k), (int, float)) or pol[k] < 0:
            raise ValueError(f"policy.{k} 应为非负数")
    if pol["confirm"] < 1:
        raise ValueError("policy.confirm 至少为 1")
    idx = doc.get("indices")
    if not isinstance(idx, dict) or not idx:
        raise ValueError("indices 应为 {腾讯指数代码: 名称}")
    rules = doc.get("rules")
    if not isinstance(rules, dict):
        raise ValueError("rules 应为对象")
    for name, r in rules.items():
        if name not in LABELS:
            raise ValueError(f"没有这条规则：{name}（可用：{'、'.join(LABELS)}）")
        if not isinstance(r, dict):
            raise ValueError(f"rules.{name} 应为对象")
        for k in ("enabled", "trigger"):
            if not isinstance(r.get(k), bool):
                raise ValueError(f"rules.{name}.{k} 应为 true / false")
        if r.get("side") not in SIDES:
            raise ValueError(f"rules.{name}.side 应为 {SIDES}")
        if r.get("scope") not in SCOPES[name]:
            raise ValueError(f"rules.{name}.scope 应为 {SCOPES[name]}")
        for k, v in r.items():
            if k in ("enabled", "trigger", "side", "scope"):
                continue
            vals = v.values() if isinstance(v, dict) else [v]
            if not all(isinstance(x, (int, float)) and not isinstance(x, bool) and x >= 0 for x in vals):
                raise ValueError(f"rules.{name}.{k} 应为非负数（或 {{指数代码: 数}}）")
        if "confirm" in r and r["confirm"] < 1:
            raise ValueError(f"rules.{name}.confirm 至少为 1")
    return doc


def load_cfg(path: str | None = None) -> dict:
    doc = C.load_json(path or CFG_PATH)
    if doc is None:
        raise ValueError(f"盯盘配置不可用：{path or CFG_PATH}")
    return validate(doc)


def in_windows(t: dt.datetime, wins) -> bool:
    return any(_hm(a) <= t.time() <= _hm(b) for a, b in wins)


def seconds_to_window(t: dt.datetime, wins) -> float | None:
    """距今天下一个时段开始的秒数；今天已没有时段返回 None。"""
    starts = [t.replace(hour=_hm(a).hour, minute=_hm(a).minute, second=0, microsecond=0) for a, _ in wins]
    later = [s for s in starts if s > t]
    return (min(later) - t).total_seconds() if later else None


def trading_minutes(t: dt.datetime) -> float:
    """09:30 起已连续竞价的分钟数（午休不计）：11:30 = 120，13:00 = 120，15:00 = 240。"""
    m = t.hour * 60 + t.minute + t.second / 60
    am = min(max(m - 570, 0), 120)
    pm = min(max(m - 780, 0), 120)
    return am + pm


# ================================================================ 标的与关键位

@dataclass
class Sec:
    code: str
    name: str
    held: bool
    supports: list = field(default_factory=list)       # [(标签, 价格)]
    resistances: list = field(default_factory=list)
    atr: float | None = None                           # ATR20 占价格 %


def _levels(pairs) -> list:
    out = []
    for p in pairs or []:
        try:
            label, price = p[0], C.to_float(p[1])
        except (TypeError, IndexError):
            continue
        if price and price > 0:
            out.append((str(label), price))
    return out


def universe(trade_date: str) -> dict[str, Sec]:
    """持仓 + 自选；关键位取当天盘前 compute/levels.json（没有就为空，突破 / 破位 / 企稳类规则不成立）。"""
    from fw.daily import DailyPack
    from fw.store import ledger
    lv = DailyPack(trade_date).read("compute/levels.json") or {}
    hl = {str(x.get("code")): x for x in lv.get("levels") or []}
    wl = {str(x.get("code")): x for x in lv.get("watch_levels") or []}
    out: dict[str, Sec] = {}
    for r in ledger.holdings_rows(derive=False):
        c = str(r["code"])
        x = hl.get(c) or {}
        out[c] = Sec(c, r.get("name") or x.get("name") or c, True, _levels(x.get("supports")), _levels(x.get("resistances")),
                     C.to_float(x.get("atr20_pct")))
    for r in ledger.watchlist_rows():
        c = str(r["code"])
        if c in out:
            continue
        x = wl.get(c) or {}
        out[c] = Sec(c, r.get("name") or x.get("name") or c, False, _levels(x.get("supports")), _levels(x.get("resistances")))
    return out


# ================================================================ 采样（联网，线程里跑）

def _flows(codes, prefer: str | None) -> list[dict]:
    """主力资金：东财批量优先；当天已经回退过新浪就一直用新浪（两家主力口径不同，来回切会打断窗口差值）。"""
    from fw.sources import capital
    from fw.sources._http import DataSourceError
    if prefer != "新浪":
        try:
            return capital.em_fund_flow_realtime(codes)
        except DataSourceError:
            pass
    out = []
    for c in codes:
        try:
            r = capital.sina_fund_flow_daily(c, 1)[0]
        except (DataSourceError, IndexError):
            continue
        out.append({"code": c, "date": r.get("date"), "main_net": r.get("main_net"), "super_net": r.get("super_net"), "source": "新浪"})
    return out


def sample(codes, indices, t: dt.datetime | None = None, flow_pref: str | None = None) -> dict:
    """一次采样：行情（腾讯批量）+ 主力资金（见 _flows）+ 指数。单项失败记 errors。"""
    from fw.sources import quotes
    from fw.sources._http import normalize
    t = t or C.now()
    out = {"kind": "stock", "at": C.iso(t), "stocks": {}, "indices": {}, "errors": []}
    codes = list(codes)
    try:
        for q in quotes.realtime_quotes(codes):
            if q.get("error") or not q.get("price") or not q.get("is_today"):
                continue
            out["stocks"][str(q["code"])] = {
                "price": q["price"], "pct": q.get("pct"), "high": q.get("high"), "low": q.get("low"),
                "volume": q.get("volume"), "amount": (q.get("amount_wan") or 0) * 1e4 or None, "vr": q.get("volume_ratio"),
                "limit_up": q.get("limit_up"), "limit_down": q.get("limit_down"),
                "float_mv": (q.get("float_mv_yi") or 0) * 1e8 or None}
    except Exception as e:  # noqa: BLE001
        out["errors"].append(f"行情: {type(e).__name__}: {e}")
    a_codes = [c for c in codes if normalize(c)["market"] != "hk" and c in out["stocks"]]
    if a_codes:
        today = C.today_str(t)
        try:
            for f in _flows(a_codes, flow_pref):
                s = out["stocks"].get(str(f.get("code")))
                if s is None or (f.get("date") and C.norm_date(f["date"]) != today):
                    continue
                s.update(main=f.get("main_net"), super=f.get("super_net"), flow_src=f.get("source"))
        except Exception as e:  # noqa: BLE001
            out["errors"].append(f"资金流: {type(e).__name__}: {e}")
    try:
        for i in quotes.index_quotes(list(indices)):
            if i.get("price"):
                out["indices"][i["symbol"]] = {"name": indices.get(i["symbol"]) or i.get("name"), "price": i["price"], "pct": i.get("pct")}
    except Exception as e:  # noqa: BLE001
        out["errors"].append(f"指数: {type(e).__name__}: {e}")
    return out


def sample_market(t: dt.datetime | None = None) -> dict:
    """两市主力净流入（东财，亿元）+ 上涨家数占比（新浪，约 14 秒）。拿不到就留空，不臆造。"""
    from fw.sources import market_flow as MF
    t = t or C.now()
    out = {"kind": "market", "at": C.iso(t), "errors": []}
    try:
        mf = MF.main_flow()
        if mf.get("as_of") == C.today_str(t) and mf.get("today_yi") is not None:
            out["main_yi"] = mf["today_yi"]
        out["errors"] += mf.get("errors") or []
    except Exception as e:  # noqa: BLE001
        out["errors"].append(f"主力资金: {type(e).__name__}: {e}")
    try:
        b = MF.breadth()
        if b.get("up_ratio") is not None:
            out["up_ratio"] = b["up_ratio"]
        out["errors"] += b.get("errors") or []
    except Exception as e:  # noqa: BLE001
        out["errors"].append(f"涨跌家数: {type(e).__name__}: {e}")
    return out


# ================================================================ 检测（纯计算）

def _f(v):
    return C.to_float(v)


def _wan(x) -> str:
    return f"{x / 1e4:+.0f} 万" if abs(x) < 1e8 else f"{x / 1e8:+.2f} 亿"


class Detector:
    def __init__(self, secs: dict[str, Sec] | None = None):
        self.secs = secs or {}
        self.hist: dict[str, deque] = {}            # code / 指数代码 / market → deque[(已交易分钟, 时间, 行)]
        self.streak: dict[tuple, int] = {}
        self.last_fire: dict[tuple, dt.datetime] = {}
        self.once: set = set()                      # limit_near 每天每个方向只触发一次
        self.baseline: dict = {"at": None, "rows": {}}

    # ------------------------------------------------------------ 样本
    def _push(self, key, t, row):
        tm = trading_minutes(t)
        dq = self.hist.setdefault(key, deque())
        dq.append((tm, t, row))
        while dq and dq[0][0] < tm - KEEP_MIN:
            dq.popleft()

    def push(self, s: dict):
        t = dt.datetime.fromisoformat(s["at"])
        if s.get("kind") == "market":
            row = {k: s[k] for k in ("main_yi", "up_ratio") if s.get(k) is not None}
            if row:
                self._push(MARKET, t, row)
            return t
        for code, row in (s.get("stocks") or {}).items():
            self._push(code, t, row)
        for sym, row in (s.get("indices") or {}).items():
            self._push(sym, t, row)
        return t

    def latest(self, key):
        dq = self.hist.get(key)
        return dq[-1] if dq else None

    def ago(self, key, t, n_min, early=3.0, late=0.5):
        """约 n 分钟（已交易分钟）前的样本：取不晚于 目标+late 的最近一个，且不早于 目标−early；没有返回 None。"""
        target = trading_minutes(t) - n_min
        for tm, ts, row in reversed(self.hist.get(key) or ()):
            if tm <= target + late:
                return (tm, ts, row) if tm >= target - early else None
        return None

    def set_baseline(self, t: dt.datetime):
        """盘中分析启动时调用：记下各标的 / 指数 / 大盘的最新值，作为 drift 类规则的比较基准。"""
        self.baseline = {"at": t, "rows": {k: dq[-1][2] for k, dq in self.hist.items() if dq}}

    def baseline_at(self, t: dt.datetime):
        """后台重启恢复用：取不晚于 t 的最后一个样本作为基准。"""
        rows = {}
        for k, dq in self.hist.items():
            got = [r for _, ts, r in dq if ts <= t]
            if got:
                rows[k] = got[-1]
        self.baseline = {"at": t, "rows": rows}

    # ------------------------------------------------------------ 派生指标
    def _window(self, code, t, n):
        cur, prev = self.latest(code), self.ago(code, t, n)
        if not cur or not prev:
            return None
        r, p = cur[2], prev[2]
        w = {"n": n, "p": p, "r": r, "ret": None, "dmain": None, "damount": None, "intensity": None, "wvr": None}
        if r.get("price") and p.get("price"):
            w["ret"] = (r["price"] / p["price"] - 1) * 100
        if r.get("main") is not None and p.get("main") is not None and r.get("flow_src") == p.get("flow_src"):
            w["dmain"] = r["main"] - p["main"]
        if r.get("amount") and p.get("amount"):
            w["damount"] = r["amount"] - p["amount"]
            if w["dmain"] is not None and w["damount"] > 0:
                w["intensity"] = w["dmain"] / w["damount"]
        tm, dm = cur[0], cur[0] - prev[0]
        vol, vr = _f(r.get("volume")), _f(r.get("vr"))
        if vol and vr and vr > 0 and tm >= 1 and dm > 0 and p.get("volume") is not None:
            base = vol / tm / vr                     # 5 日分钟均量
            w["wvr"] = ((vol - _f(p["volume"])) / dm) / base if base > 0 else None
        return w

    @staticmethod
    def _thr(rc, r):
        fm = _f(r.get("float_mv"))
        return max(float(rc.get("min_yuan", 0)), fm * float(rc.get("float_frac", 0)) if fm else 0.0)

    # ------------------------------------------------------------ 规则（返回 [(rule, side, msg, metrics)]）
    def stock_hits(self, code, t, rules) -> list:
        sec = self.secs.get(code)
        cur = self.latest(code)
        if not sec or not cur or cur[1] != t:
            return []
        r = cur[2]
        price = _f(r.get("price"))
        if not price:
            return []
        hits = []

        def on(name):
            rc = rules.get(name) or {}
            return rc if rc.get("enabled") and (rc.get("scope") == "all" or sec.held) else None

        def win(rc):
            return self._window(code, t, rc.get("window_min", 5))

        rc = on("accumulation")
        if rc and (w := win(rc)) and w["dmain"] is not None and w["intensity"] is not None and w["ret"] is not None:
            if (w["dmain"] >= self._thr(rc, r) and w["intensity"] >= rc["intensity"] and abs(w["ret"]) <= rc["max_abs_ret_pct"]
                    and (_f(r.get("pct")) or 0) <= rc["max_day_pct"]):
                hits.append(("accumulation", "buy", f"近 {w['n']} 分钟主力净流入 {_wan(w['dmain'])}（占成交 {w['intensity']:.0%}），"
                             f"价格只变动 {w['ret']:+.2f}%", {"dmain": w["dmain"], "intensity": w["intensity"], "ret": w["ret"]}))
        rc = on("volume_ignition")
        if rc and (w := win(rc)) and w["wvr"] is not None and w["ret"] is not None:
            lu = _f(r.get("limit_up"))
            room = (lu / price - 1) * 100 if lu else 99
            if w["wvr"] >= rc["wvr"] and w["ret"] >= rc["min_ret_pct"] and (w["dmain"] or 0) > 0 and room > rc["limit_gap_pct"]:
                hits.append(("volume_ignition", "buy", f"近 {w['n']} 分钟窗口量比 {w['wvr']:.1f}、涨 {w['ret']:+.2f}%，主力 {_wan(w['dmain'])}",
                             {"wvr": w["wvr"], "ret": w["ret"], "dmain": w["dmain"]}))
        # 突破 / 破位是量价规则：资金数据缺失时不拦（量能已确认）
        rc = on("breakout")
        if rc and sec.resistances and (w := win(rc)) and _f(w["p"].get("price")):
            p0 = _f(w["p"]["price"])
            crossed = [(lb, lv) for lb, lv in sec.resistances if p0 < lv and price >= lv * (1 + rc["margin_pct"] / 100)]
            if crossed and (w["wvr"] or 0) >= rc["wvr"] and (w["dmain"] is None or w["dmain"] >= 0):
                lb, lv = max(crossed, key=lambda x: x[1])
                hits.append(("breakout", "buy", f"上破 {lb} {lv:g}（{w['n']} 分钟前 {p0:g}），窗口量比 {(w['wvr'] or 0):.1f}"
                             + (f"，主力 {_wan(w['dmain'])}" if w["dmain"] is not None else ""), {"level": lv, "label": lb, "wvr": w["wvr"]}))
        rc = on("support_rebound")
        low = _f(r.get("low"))
        if rc and sec.supports and low and (w := win(rc)) and (w["dmain"] or 0) > 0:
            for lb, lv in sorted(sec.supports, key=lambda x: -x[1]):
                if lv * (1 - rc["near_below_pct"] / 100) <= low <= lv * (1 + rc["near_above_pct"] / 100) \
                        and price >= low * (1 + rc["rebound_pct"] / 100):
                    hits.append(("support_rebound", "buy", f"回踩 {lb} {lv:g}（最低 {low:g}）后反弹 {(price / low - 1) * 100:+.2f}%，"
                                 f"近 {w['n']} 分钟主力 {_wan(w['dmain'])}", {"level": lv, "label": lb, "low": low}))
                    break
        rc = on("persistent_inflow")
        if rc:
            n = rc.get("window_min", 20)
            tm_now = cur[0]
            pts = [(tm, row) for tm, _, row in self.hist[code] if tm >= tm_now - n and row.get("main") is not None]
            src = r.get("flow_src")
            pts = [x for x in pts if x[1].get("flow_src") == src]
            if len(pts) >= max(3, int(n * 0.6)) and r.get("main") is not None:
                steps = [b[1]["main"] - a[1]["main"] for a, b in zip(pts, pts[1:])]
                up = sum(1 for s in steps if s > 0) / len(steps)
                total = pts[-1][1]["main"] - pts[0][1]["main"]
                if up >= rc["up_frac"] and total >= self._thr(rc, r):
                    hits.append(("persistent_inflow", "buy", f"近 {n} 分钟 {up:.0%} 的分钟主力净额在增加，累计 {_wan(total)}",
                                 {"up_frac": up, "dmain": total}))
        rc = on("breakdown")
        if rc and sec.supports and (w := win(rc)) and _f(w["p"].get("price")):
            p0 = _f(w["p"]["price"])
            broken = [(lb, lv) for lb, lv in sec.supports if p0 > lv and price <= lv * (1 - rc["margin_pct"] / 100)]
            if broken and ((w["wvr"] or 0) >= rc["wvr"] or (w["dmain"] is not None and w["dmain"] < 0)):
                lb, lv = min(broken, key=lambda x: x[1])
                hits.append(("breakdown", "sell", f"跌破 {lb} {lv:g}（{w['n']} 分钟前 {p0:g}）"
                             + (f"，窗口量比 {w['wvr']:.1f}" if w["wvr"] is not None else "")
                             + (f"，主力 {_wan(w['dmain'])}" if w["dmain"] is not None else ""), {"level": lv, "label": lb}))
        rc = on("distribution")
        if rc and (w := win(rc)) and w["dmain"] is not None and w["intensity"] is not None:
            if w["dmain"] <= -self._thr(rc, r) and w["intensity"] <= -rc["intensity"]:
                hits.append(("distribution", "sell", f"近 {w['n']} 分钟主力净流出 {_wan(w['dmain'])}（占成交 {w['intensity']:.0%}）"
                             + (f"，价格 {w['ret']:+.2f}%" if w["ret"] is not None else ""), {"dmain": w["dmain"], "intensity": w["intensity"]}))
        rc = on("plunge")
        if rc and (w := win(rc)) and w["ret"] is not None:
            th = max(rc["min_drop_pct"], rc.get("atr_k", 0) * (sec.atr or 0))
            if w["ret"] <= -th:
                hits.append(("plunge", "sell", f"近 {w['n']} 分钟跌 {w['ret']:.2f}%（阈值 {th:.2f}%）", {"ret": w["ret"], "th": th}))
        rc = on("drift")
        base = (self.baseline["rows"].get(code) or {})
        if rc and base.get("pct") is not None and r.get("pct") is not None:
            diff = _f(r["pct"]) - _f(base["pct"])
            th = max(rc["held_pct"] if sec.held else rc["watch_pct"], rc.get("atr_k", 0) * (sec.atr or 0))
            if abs(diff) >= th:
                hits.append(("drift", "buy" if diff > 0 else "sell", f"较上次分析涨跌幅变化 {diff:+.2f} 个百分点（{_f(base['pct']):+.2f}% → "
                             f"{_f(r['pct']):+.2f}%，阈值 {th:.2f}）", {"diff": diff, "th": th}))
        rc = on("limit_near")
        if rc:
            lu, ld = _f(r.get("limit_up")), _f(r.get("limit_down"))
            if lu and (lu - price) / price * 100 <= rc["gap_pct"]:
                hits.append(("limit_near", "buy", f"距涨停 {lu:g} 仅 {(lu / price - 1) * 100:.2f}%", {"limit": lu}))
            elif ld and (price - ld) / price * 100 <= rc["gap_pct"]:
                hits.append(("limit_near", "sell", f"距跌停 {ld:g} 仅 {(1 - ld / price) * 100:.2f}%", {"limit": ld}))
        return [h for h in hits if (rules[h[0]]["side"] in ("both", h[1]))]

    def index_hits(self, sym, t, rules) -> list:
        cur = self.latest(sym)
        if not cur or cur[1] != t:
            return []
        r, hits = cur[2], []
        rc = rules.get("index_speed") or {}
        th = (rc.get("pct") or {}).get(sym)
        if rc.get("enabled") and th:
            prev = self.ago(sym, t, rc.get("window_min", 5))
            if prev and prev[2].get("price") and r.get("price"):
                ret = (r["price"] / prev[2]["price"] - 1) * 100
                if abs(ret) >= th:
                    hits.append(("index_speed", "buy" if ret > 0 else "sell", f"近 {rc.get('window_min', 5)} 分钟 {ret:+.2f}%（阈值 {th}）",
                                 {"ret": ret}))
        rc = rules.get("index_drift") or {}
        th = (rc.get("pct") or {}).get(sym)
        base = self.baseline["rows"].get(sym) or {}
        if rc.get("enabled") and th and base.get("pct") is not None and r.get("pct") is not None:
            diff = r["pct"] - base["pct"]
            if abs(diff) >= th:
                hits.append(("index_drift", "buy" if diff > 0 else "sell", f"较上次分析 {diff:+.2f} 个百分点（{base['pct']:+.2f}% → {r['pct']:+.2f}%）",
                             {"diff": diff}))
        return hits

    def market_hits(self, t, rules) -> list:
        cur = self.latest(MARKET)
        if not cur or cur[1] != t:
            return []
        r, hits = cur[2], []
        rc = rules.get("market_flow_turn") or {}
        if rc.get("enabled") and r.get("main_yi") is not None:
            v = r["main_yi"]
            prev = self.ago(MARKET, t, rc.get("window_min", 15), early=6.0, late=2.5)
            dq = [x for x in self.hist[MARKET] if x[2].get("main_yi") is not None]
            last = dq[-2][2]["main_yi"] if len(dq) >= 2 else None
            if prev and prev[2].get("main_yi") is not None and abs(v - prev[2]["main_yi"]) >= rc["delta_yi"]:
                d = v - prev[2]["main_yi"]
                hits.append(("market_flow_turn", "buy" if d > 0 else "sell",
                             f"两市主力净流入 {rc.get('window_min', 15)} 分钟变化 {d:+.1f} 亿（{prev[2]['main_yi']:+.1f} → {v:+.1f} 亿）", {"delta_yi": d, "yi": v}))
            elif last is not None and (last > 0) != (v > 0) and abs(v) >= rc["flip_min_yi"]:
                hits.append(("market_flow_turn", "buy" if v > 0 else "sell", f"两市主力净流入由 {last:+.1f} 亿翻为 {v:+.1f} 亿", {"yi": v}))
        rc = rules.get("breadth_shift") or {}
        base = self.baseline["rows"].get(MARKET) or {}
        if rc.get("enabled") and r.get("up_ratio") is not None and base.get("up_ratio") is not None:
            diff = r["up_ratio"] - base["up_ratio"]
            if abs(diff) >= rc["up_ratio_pp"]:
                hits.append(("breadth_shift", "buy" if diff > 0 else "sell",
                             f"上涨家数占比较上次分析 {diff:+.1f} 个百分点（{base['up_ratio']:.1f}% → {r['up_ratio']:.1f}%）", {"diff": diff}))
        return [h for h in hits if (rules[h[0]]["side"] in ("both", h[1]))]

    # ------------------------------------------------------------ 确认与冷却
    def settle(self, kind: str, found: dict, t: dt.datetime, cfg: dict, prices: dict) -> list[dict]:
        """found：{code: [(rule, side, msg, metrics)]}。连续 confirm 次成立 → 事件；冷却期内不重复。"""
        pol, rules = cfg["policy"], cfg["rules"]
        now_keys = {(kind, code, h[0], h[1]) for code, hs in found.items() for h in hs}
        for k in [k for k in self.streak if k[0] == kind and k not in now_keys]:
            self.streak.pop(k)
        events = []
        for code, hs in found.items():
            for rule, side, msg, metrics in hs:
                k = (kind, code, rule, side)
                self.streak[k] = self.streak.get(k, 0) + 1
                rc = rules[rule]
                if self.streak[k] < int(rc.get("confirm", pol["confirm"])):
                    continue
                last = self.last_fire.get((code, rule))
                if last and (t - last).total_seconds() < pol["cooldown_min"] * 60:
                    continue
                if rule == "limit_near":
                    if (code, side) in self.once:
                        continue
                    self.once.add((code, side))
                self.last_fire[(code, rule)] = t
                sec = self.secs.get(code)
                name = sec.name if sec else ((self.latest(code) or (0, 0, {}))[2].get("name") or ("大盘" if code == MARKET else code))
                events.append({"at": C.iso(t), "code": code, "name": name, "rule": rule, "label": LABELS[rule], "side": side,
                               "trigger": bool(rc.get("trigger")), "held": sec.held if sec else None, "price": prices.get(code),
                               "msg": msg, "metrics": {k2: (round(v, 4) if isinstance(v, float) else v) for k2, v in metrics.items()}})
        return events

    def feed(self, s: dict, cfg: dict) -> list[dict]:
        t = self.push(s)
        rules = cfg["rules"]
        if s.get("kind") == "market":
            found = {MARKET: self.market_hits(t, rules)}
            ix = self.latest("sh000001")
            return self.settle("market", found, t, cfg, {MARKET: ix[2].get("price") if ix else None})
        found = {c: self.stock_hits(c, t, rules) for c in (s.get("stocks") or {})}
        found.update({sym: self.index_hits(sym, t, rules) for sym in (s.get("indices") or {})})
        prices = {**{c: r.get("price") for c, r in (s.get("stocks") or {}).items()},
                  **{c: r.get("price") for c, r in (s.get("indices") or {}).items()}}
        return self.settle("stock", {k: v for k, v in found.items() if v}, t, cfg, prices)


# ================================================================ 拉起策略

def should_fire(now: dt.datetime, cfg: dict, pending: list, *, last_analysis_at: dt.datetime | None, next_fixed: dt.datetime | None,
                signal_runs: int, busy: bool, paused: bool) -> tuple[bool, str]:
    trig = [e for e in pending if e.get("trigger")]
    if not trig:
        return False, "没有可触发分析的事件"
    pol = cfg["policy"]
    if paused:
        return False, "intraday 定时已暂停，不拉起"
    if not in_windows(now, cfg["trigger_windows"]):
        return False, "不在可拉起分析的时段，并入下一次分析"
    if busy:
        return False, "盘中分析正在运行，结束后再判断"
    if signal_runs >= pol["max_per_day"]:
        return False, f"今天信号触发的分析已达上限 {pol['max_per_day']} 次，并入下一个定时时点"
    if last_analysis_at and (now - last_analysis_at).total_seconds() < pol["min_gap_min"] * 60:
        return False, f"距上次分析不足 {pol['min_gap_min']} 分钟"
    if next_fixed and (next_fixed - now).total_seconds() <= pol["merge_before_min"] * 60:
        return False, f"并入 {next_fixed:%H:%M} 定时分析"
    names = "；".join(f"{e['name']} {e['label']}" for e in trig[:6]) + (f" 等 {len(trig)} 条" if len(trig) > 6 else "")
    return True, names


# ================================================================ 一个交易日的状态（fw-daemon 持有）

def samples_path(trade_date: str) -> str:
    from fw.daily import DailyPack
    return DailyPack(trade_date).path(SAMPLES_REL)


def read_samples(trade_date: str) -> list[dict]:
    p = samples_path(trade_date)
    out = []
    if not os.path.exists(p):
        return out
    with open(p, encoding="utf-8") as f:
        for line in f:
            try:
                out.append(json.loads(line))
            except ValueError:
                continue
    return out


def load_day(trade_date: str) -> dict:
    """线程里跑：交易日判断、标的与关键位、今天已有的样本 / 事件 / 盘中分析记录（后台重启恢复）。"""
    from fw.flows.common import is_trading_day
    from fw.store import db
    ok, why = is_trading_day(trade_date)
    info = {"trade_date": trade_date, "trading": ok, "why": why}
    if not ok:
        return info
    with db.session() as conn:
        evs = db.rows(conn, "SELECT * FROM monitor_events WHERE trade_date=? ORDER BY id", (trade_date,))
        runs = db.rows(conn, "SELECT started_at, trigger FROM job_runs WHERE flow='intraday' AND trade_date=? AND started_at IS NOT NULL "
                             "ORDER BY started_at", (trade_date,))
    for e in evs:
        e["metrics"] = json.loads(e["metrics"]) if e.get("metrics") else {}
        e["trigger"] = bool(e["trigger"])
        e["held"] = None if e.get("held") is None else bool(e["held"])
        e["label"] = LABELS.get(e["rule"], e["rule"])   # 库里不存 label，按规则补回（should_fire / 盘中上下文要用）
    info.update(secs=universe(trade_date), samples=read_samples(trade_date), events=evs,
                signal_runs=sum(1 for r in runs if r["trigger"] == "signal"),
                last_analysis_at=dt.datetime.fromisoformat(runs[-1]["started_at"]) if runs else None)
    return info


def save(trade_date: str, s: dict | None, events: list[dict]):
    """线程里跑：样本追加到 samples.jsonl，事件写 monitor_events（回填 id）。"""
    if s is not None:
        p = samples_path(trade_date)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        C.append_text(p, json.dumps(s, ensure_ascii=False, separators=(",", ":")) + "\n")
    if not events:
        return
    from fw.store import db
    with db.session() as conn:
        for e in events:
            cur = conn.execute("INSERT INTO monitor_events(trade_date, at, code, name, rule, side, trigger, held, price, msg, metrics, created_at) "
                               "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                               (trade_date, e["at"], e["code"], e["name"], e["rule"], e["side"], int(e["trigger"]),
                                None if e["held"] is None else int(e["held"]), e["price"], e["msg"],
                                json.dumps(e["metrics"], ensure_ascii=False), C.iso()))
            e["id"] = cur.lastrowid


def link_events(ids: list[int], run_id: str):
    if not ids:
        return
    from fw.store import db
    with db.session() as conn:
        conn.executemany("UPDATE monitor_events SET run_id=? WHERE id=?", [(run_id, i) for i in ids])


class Monitor:
    """事件循环里使用（除 load_day / save / link_events 外都不阻塞）。"""

    def __init__(self):
        self.day: str | None = None
        self.trading: bool | None = None
        self.det = Detector()
        self.pending: list[dict] = []
        self.last_analysis_at: dt.datetime | None = None
        self.signal_runs = 0
        self.last_sample: dict | None = None
        self.last_market_at: dt.datetime | None = None
        self.universe_at: dt.datetime | None = None
        self.last_decision: str | None = None
        self.flow_pref: str | None = None          # 当天资金流来源（回退新浪后保持新浪）

    def _note_flow(self, s: dict):
        srcs = [r.get("flow_src") for r in (s.get("stocks") or {}).values() if r.get("flow_src")]
        if "新浪" in srcs:
            self.flow_pref = "新浪"

    def start_day(self, info: dict):
        self.day, self.trading = info["trade_date"], info["trading"]
        self.det, self.pending, self.signal_runs, self.last_analysis_at = Detector(), [], 0, None
        self.last_sample = self.last_market_at = self.last_decision = self.flow_pref = None
        if not self.trading:
            return
        self.det.secs = info["secs"]
        self.universe_at = C.now()
        for s in info["samples"]:
            t = self.det.push(s)
            if s.get("kind") == "market":
                self.last_market_at = t
            else:
                self._note_flow(s)
        for e in info["events"]:
            t = dt.datetime.fromisoformat(e["at"])
            self.det.last_fire[(e["code"], e["rule"])] = t
            if e["rule"] == "limit_near":
                self.det.once.add((e["code"], e["side"]))
            if not e.get("run_id"):
                self.pending.append(e)
        self.signal_runs = info["signal_runs"]
        self.last_analysis_at = info["last_analysis_at"]
        if self.last_analysis_at:
            self.det.baseline_at(self.last_analysis_at)

    def refresh_universe(self, secs: dict):
        """盘中调仓 / 改自选后更新标的；新标的从空窗口开始积累。"""
        self.det.secs = secs
        self.universe_at = C.now()

    def feed(self, s: dict, cfg: dict) -> list[dict]:
        events = self.det.feed(s, cfg)
        if s.get("kind") == "market":
            self.last_market_at = dt.datetime.fromisoformat(s["at"])
        else:
            self._note_flow(s)
            self.last_sample = {"at": s["at"], "stocks": len(s.get("stocks") or {}), "errors": s.get("errors") or [],
                                "flow": self.flow_pref or "东方财富"}
            if self.det.baseline["at"] is None:          # 今天还没有任何分析：以第一个样本为基准
                self.det.set_baseline(dt.datetime.fromisoformat(s["at"]))
        self.pending += events
        return events

    def take_for_run(self, trigger: str, t: dt.datetime) -> tuple[dict, list[int]]:
        """一次盘中分析启动：带走待处理事件、更新基线与上次分析时间。返回（上下文载荷，事件 id）。"""
        evs, self.pending = self.pending, []
        payload = {"trigger": trigger, "since": C.iso(self.last_analysis_at) if self.last_analysis_at else None,
                   "events": [{k: e.get(k) for k in ("at", "code", "name", "rule", "label", "side", "trigger", "held", "price", "msg")}
                              for e in evs]}
        self.last_analysis_at = t
        self.det.set_baseline(t)
        if trigger == "signal":
            self.signal_runs += 1
        return payload, [e["id"] for e in evs if e.get("id")]

    def status(self) -> dict:
        return {"trade_date": self.day, "trading": self.trading, "codes": len(self.det.secs), "last_sample": self.last_sample,
                "last_market_at": C.iso(self.last_market_at) if self.last_market_at else None, "pending": len(self.pending),
                "pending_trigger": sum(1 for e in self.pending if e.get("trigger")), "signal_runs": self.signal_runs,
                "last_analysis_at": C.iso(self.last_analysis_at) if self.last_analysis_at else None, "decision": self.last_decision}


# ================================================================ 上下文（盘中分析读取）

def _side(e) -> str:
    return "偏多" if e.get("side") == "buy" else "偏空"


def context_lines(payload: dict | None) -> tuple[list[str], dict[str, list[str]], set]:
    """→（大盘段行，{code: 逐股行}，证据键）。证据键：mon.<code>.<rule>，大盘为 mon.market.<rule> / mon.<指数代码>.<rule>。"""
    if not payload:
        return [], {}, set()
    evs = payload.get("events") or []
    trig = payload.get("trigger")
    head = ("由盯盘信号触发" if trig == "signal" else "定时时点") + (f"；自 {payload['since'][11:16]} 上次分析以来" if payload.get("since") else "")
    M = ["## 本次分析触发原因（盯盘）", f"- {head}，盯盘记录 {len(evs)} 条事件" + ("（无）" if not evs else "")]
    per: dict[str, list[str]] = {}
    keys = set()
    market = [e for e in evs if e["rule"] in INDEX_RULES + MARKET_RULES]
    for e in market:
        k = f"mon.{e['code']}.{e['rule']}"
        keys.add(k)
        M.append(f"- [{k}] {e['at'][11:16]} {e['name']} {e['label']}（{_side(e)}）：{e['msg']}")
    stock = [e for e in evs if e not in market]
    if stock:
        M.append("- 个股：" + "；".join(f"{e['name']} {e['label']}（{_side(e)}{'，触发' if e.get('trigger') else ''}）" for e in stock[:12])
                 + (f" 等 {len(stock)} 条" if len(stock) > 12 else "") + "（详见逐股「盯盘」）")
    M.append("- 盯盘事件只说明「为什么现在分析」，不是交易指令；是否操作仍按信号卡、执行计划与上限判断")
    for e in stock:
        k = f"mon.{e['code']}.{e['rule']}"
        keys.add(k)
        per.setdefault(e["code"], []).append(f"  - [{k}] {e['at'][11:16]} {e['label']}（{_side(e)}）：{e['msg']}")
    return M, per, keys


# ================================================================ 事后评估（收盘后）

def evaluate(trade_date: str) -> dict:
    """回填当天每条事件之后 30 个交易分钟与收盘的涨跌（%）；按规则汇总命中（买方看涨、卖方看跌）。"""
    from fw.store import db
    trade_date = C.norm_date(trade_date)
    series: dict[str, list] = {}
    for s in read_samples(trade_date):
        if s.get("kind") == "market":
            continue
        t = dt.datetime.fromisoformat(s["at"])
        tm = trading_minutes(t)
        for k, r in list((s.get("stocks") or {}).items()) + list((s.get("indices") or {}).items()):
            if r.get("price"):
                series.setdefault(k, []).append((tm, r["price"]))
    with db.session() as conn:
        evs = db.rows(conn, "SELECT id, at, code, rule, side, price FROM monitor_events WHERE trade_date=?", (trade_date,))
        stats: dict[str, dict] = {}
        n = 0
        for e in evs:
            ser = series.get(e["code"] if e["code"] != MARKET else "sh000001") or []
            if not ser:
                continue
            tm0 = trading_minutes(dt.datetime.fromisoformat(e["at"]))
            p0 = e["price"] or next((p for tm, p in ser if tm >= tm0), None)
            if not p0:
                continue
            p30 = next((p for tm, p in ser if tm >= tm0 + 30), None)
            r30 = round((p30 / p0 - 1) * 100, 3) if p30 else None
            rc = round((ser[-1][1] / p0 - 1) * 100, 3)
            conn.execute("UPDATE monitor_events SET ret_30m=?, ret_close=?, evaluated_at=? WHERE id=?", (r30, rc, C.iso(), e["id"]))
            n += 1
            sign = 1 if e["side"] == "buy" else -1
            st = stats.setdefault(e["rule"], {"n": 0, "hit_30m": 0, "n_30m": 0, "avg_close": 0.0})
            st["n"] += 1
            st["avg_close"] += sign * rc
            if r30 is not None:
                st["n_30m"] += 1
                st["hit_30m"] += int(sign * r30 > 0)
    for st in stats.values():
        st["avg_close"] = round(st["avg_close"] / st["n"], 3)
        st["hit_rate_30m"] = round(st["hit_30m"] / st["n_30m"], 3) if st["n_30m"] else None
    return {"trade_date": trade_date, "events": len(evs), "evaluated": n, "by_rule": stats}


# ================================================================ 命令行

def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="fw monitor", description="实时盯盘排障")
    ap.add_argument("sub", choices=("once", "status", "eval", "check"))
    ap.add_argument("--date")
    ap.add_argument("--market", action="store_true", help="once 时同时采样两市主力资金与涨跌家数（约 17 秒）")
    a = ap.parse_args(argv)
    d = C.norm_date(a.date) if a.date else C.today_str()

    def p(obj):
        print(json.dumps(obj, ensure_ascii=False, indent=1, default=str))

    if a.sub == "check":
        cfg = load_cfg()
        p({"ok": True, "enabled": cfg["enabled"], "rules": {k: v["enabled"] for k, v in cfg["rules"].items()}})
    elif a.sub == "once":
        cfg = load_cfg()
        secs = universe(d)
        s = sample(secs, cfg["indices"])
        rows = [{"code": c, "name": secs[c].name, "held": secs[c].held, "price": r.get("price"), "pct": r.get("pct"),
                 "vr": r.get("vr"), "main_wan": round(r["main"] / 1e4) if r.get("main") is not None else None, "flow": r.get("flow_src"),
                 "supports": len(secs[c].supports), "resistances": len(secs[c].resistances)} for c, r in s["stocks"].items()]
        out = {"at": s["at"], "codes": len(secs), "sampled": len(rows), "indices": s["indices"], "errors": s["errors"], "stocks": rows,
               "missing": [c for c in secs if c not in s["stocks"]]}
        if a.market:
            out["market"] = sample_market()
        p(out)
    elif a.sub == "status":
        from fw import control
        from fw.store import db
        with db.session() as conn:
            evs = db.rows(conn, "SELECT at, code, name, rule, side, trigger, msg, run_id, ret_30m, ret_close FROM monitor_events "
                                "WHERE trade_date=? ORDER BY id", (d,))
        alive, hb = control.daemon_alive()
        p({"trade_date": d, "daemon_alive": alive, "monitor": (hb or {}).get("monitor"), "events": len(evs),
           "consumed": sum(1 for e in evs if e["run_id"]), "rows": evs[-30:]})
    elif a.sub == "eval":
        p(evaluate(d))
    return 0


if __name__ == "__main__":
    sys.exit(main())
