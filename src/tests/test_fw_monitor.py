"""实时盯盘：派生指标、各规则、连续确认与冷却、拉起策略、上下文、落盘恢复、事后评估、daemon 插入盘中分析。
全部离线：样本手工构造，fw.db / daily 用临时目录；不读线上 config/monitor.json 的阈值（只校验它能通过）。"""
import asyncio
import copy
import datetime as dt
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fw_testbase import TempEnv  # noqa: E402

from fw import common as C  # noqa: E402
from fw import monitor as M  # noqa: E402
from fw.flows import schedule as S  # noqa: E402

DAY = "2026-11-27"   # 周五


def t(hm, day=DAY):
    return dt.datetime.fromisoformat(f"{day}T{hm}").replace(tzinfo=C.TZ)


def at(i, start="10:00"):
    return t(start) + dt.timedelta(minutes=i)


CFG = {
    "enabled": True, "interval_s": 60, "market_interval_s": 300,
    "sample_windows": [["09:30", "11:30"], ["13:00", "15:00"]],
    "trigger_windows": [["09:31", "11:28"], ["13:01", "14:55"]],
    "policy": {"min_gap_min": 10, "merge_before_min": 5, "max_per_day": 12, "confirm": 2, "cooldown_min": 30},
    "indices": {"sh000001": "上证指数", "sz399006": "创业板指"},
    "rules": {
        "accumulation": {"enabled": True, "trigger": True, "side": "buy", "scope": "all", "window_min": 15, "min_yuan": 5e6,
                         "float_frac": 0.0002, "intensity": 0.25, "max_abs_ret_pct": 0.8, "max_day_pct": 5.0},
        "volume_ignition": {"enabled": True, "trigger": True, "side": "buy", "scope": "all", "window_min": 5, "wvr": 3.0,
                            "min_ret_pct": 1.0, "limit_gap_pct": 1.0},
        "breakout": {"enabled": True, "trigger": True, "side": "buy", "scope": "all", "window_min": 5, "margin_pct": 0.2, "wvr": 1.5},
        "support_rebound": {"enabled": True, "trigger": True, "side": "buy", "scope": "all", "window_min": 10,
                            "near_above_pct": 0.5, "near_below_pct": 2.0, "rebound_pct": 1.2},
        "persistent_inflow": {"enabled": True, "trigger": False, "side": "buy", "scope": "all", "window_min": 20, "up_frac": 0.7,
                              "min_yuan": 1e7, "float_frac": 0.0004},
        "breakdown": {"enabled": True, "trigger": True, "side": "sell", "scope": "held", "window_min": 5, "margin_pct": 0.2, "wvr": 1.5},
        "distribution": {"enabled": True, "trigger": True, "side": "sell", "scope": "held", "window_min": 15, "min_yuan": 5e6,
                         "float_frac": 0.0002, "intensity": 0.25},
        "plunge": {"enabled": True, "trigger": True, "side": "sell", "scope": "held", "window_min": 5, "min_drop_pct": 1.5, "atr_k": 0.6},
        "drift": {"enabled": True, "trigger": True, "side": "both", "scope": "all", "held_pct": 2.5, "watch_pct": 3.5, "atr_k": 1.0},
        "limit_near": {"enabled": True, "trigger": True, "side": "both", "scope": "all", "gap_pct": 1.5},
        "index_speed": {"enabled": True, "trigger": True, "side": "both", "scope": "market", "window_min": 5,
                        "pct": {"sh000001": 0.35, "sz399006": 0.7}},
        "index_drift": {"enabled": True, "trigger": True, "side": "both", "scope": "market", "pct": {"sh000001": 0.8, "sz399006": 1.5}},
        "market_flow_turn": {"enabled": True, "trigger": True, "side": "both", "scope": "market", "window_min": 15, "confirm": 1,
                             "delta_yi": 60, "flip_min_yi": 30},
        "breadth_shift": {"enabled": True, "trigger": True, "side": "both", "scope": "market", "confirm": 1, "up_ratio_pp": 15},
    }}


def only(cfg, *names):
    c = copy.deepcopy(cfg)
    for k, v in c["rules"].items():
        v["enabled"] = k in names
    return c


def row(price, *, pct=0.5, main=0.0, amount=1e8, volume=1e5, vr=1.0, low=None, src="东方财富", lu=None, ld=None, fmv=1e10):
    return {"price": price, "pct": pct, "high": price, "low": low if low is not None else price, "volume": volume, "amount": amount,
            "vr": vr, "limit_up": lu or round(price * 1.1, 2), "limit_down": ld or round(price * 0.9, 2), "float_mv": fmv,
            "main": main, "flow_src": src}


def snap(when, stocks=None, indices=None):
    return {"kind": "stock", "at": C.iso(when), "stocks": stocks or {}, "indices": indices or {}, "errors": []}


def det(held=True, **kw):
    sec = M.Sec("600000", "测试股", held, kw.get("supports", []), kw.get("resistances", []), kw.get("atr"))
    return M.Detector({"600000": sec})


def feed_all(d, samples, cfg):
    out = []
    for s in samples:
        out += d.feed(s, cfg)
    return out


class ConfigTest(unittest.TestCase):
    def test_shipped_config_is_valid(self):
        cfg = M.load_cfg()
        self.assertEqual(set(cfg["rules"]), set(M.LABELS))

    def test_bad_config_rejected(self):
        for mutate, msg in ((lambda c: c["rules"].update(foo={}), "没有这条规则"),
                            (lambda c: c["rules"]["plunge"].update(min_drop_pct=-1), "非负数"),
                            (lambda c: c["policy"].update(confirm=0), "至少为 1"),
                            (lambda c: c.update(trigger_windows=[["11:00", "10:00"]]), "起点应早于终点"),
                            (lambda c: c["rules"]["breakdown"].update(scope="market"), "scope")):
            c = copy.deepcopy(CFG)
            mutate(c)
            with self.assertRaisesRegex(ValueError, msg):
                M.validate(c)

    def test_trading_minutes_and_windows(self):
        self.assertEqual(M.trading_minutes(t("09:30")), 0)
        self.assertEqual(M.trading_minutes(t("11:30")), 120)
        self.assertEqual(M.trading_minutes(t("12:15")), 120)
        self.assertEqual(M.trading_minutes(t("13:30")), 150)
        self.assertEqual(M.trading_minutes(t("15:00")), 240)
        self.assertTrue(M.in_windows(t("13:00"), CFG["sample_windows"]))
        self.assertFalse(M.in_windows(t("12:00"), CFG["sample_windows"]))
        self.assertEqual(M.seconds_to_window(t("12:00"), CFG["sample_windows"]), 3600)
        self.assertIsNone(M.seconds_to_window(t("15:30"), CFG["sample_windows"]))


class RuleTest(unittest.TestCase):
    def test_accumulation_needs_two_confirms_then_cools_down(self):
        d = det()
        cfg = only(CFG, "accumulation")
        ss = [snap(at(i), {"600000": row(10.0, main=i * 1e6, amount=1e8 + i * 3e6, volume=1e5 + i * 100)}) for i in range(40)]
        fired = []
        for i, s in enumerate(ss):
            for e in d.feed(s, cfg):
                fired.append((i, e))
        self.assertEqual([i for i, _ in fired], [16])                       # i=15 第一次成立，i=16 确认；之后 30 分钟冷却
        e = fired[0][1]
        self.assertEqual((e["rule"], e["side"], e["trigger"], e["held"]), ("accumulation", "buy", True, True))
        self.assertIn("主力净流入", e["msg"])

    def test_accumulation_not_when_price_already_moving(self):
        d = det()
        ss = [snap(at(i), {"600000": row(10.0 * (1 + 0.002 * i), main=i * 1e6, amount=1e8 + i * 3e6)}) for i in range(20)]
        self.assertEqual(feed_all(d, ss, only(CFG, "accumulation")), [])

    def test_flow_source_switch_breaks_window(self):
        d = det()
        ss = [snap(at(i), {"600000": row(10.0, main=i * 1e6, amount=1e8 + i * 3e6, src="新浪" if i == 0 else "东方财富")})
              for i in range(17)]
        self.assertEqual(feed_all(d, ss, only(CFG, "accumulation")), [])    # 第 15、16 分钟比的是新浪口径 → 不算

    def test_volume_ignition_uses_window_volume_ratio(self):
        d = det()
        # 30 分钟时累计量 30 万、量比 1 → 5 日分钟均量 1 万；最近 5 分钟放了 25 万（每分钟 5 万，窗口量比 5）
        ss = []
        for i in range(36):
            vol = 1e4 * i if i <= 30 else 3e5 + 5e4 * (i - 30)
            price = 10.0 if i <= 30 else 10.0 + 0.04 * (i - 30)
            vr = 1.0 if i <= 30 else vol / i / 1e4          # 量比 = 当日分钟均量 / 5 日分钟均量（1 万）
            ss.append(snap(at(i, "09:30"), {"600000": row(price, volume=vol, vr=vr, main=i * 1e5, amount=1e8 + i * 1e6)}))
        ev = feed_all(d, ss, only(CFG, "volume_ignition"))
        self.assertEqual([e["rule"] for e in ev], ["volume_ignition"])
        self.assertGreaterEqual(ev[0]["metrics"]["wvr"], 3)

    def test_breakout_with_volume_and_breakdown_only_for_held(self):
        res = [("20日高", 10.5)]
        cfg = only(CFG, "breakout", "breakdown")
        d = det(resistances=res)
        ss = [snap(at(i), {"600000": row(10.4 if i < 6 else 10.6, volume=1e4 * i if i < 6 else 6e4 + 4e4 * (i - 5), vr=1.0,
                                         main=0 if i < 6 else 1e6 * i)}) for i in range(9)]
        ev = feed_all(d, ss, cfg)
        self.assertEqual([(e["rule"], e["metrics"]["label"]) for e in ev], [("breakout", "20日高")])
        sup = [("MA20", 9.8)]
        for held, n in ((True, 1), (False, 0)):
            d = det(held=held, supports=sup)
            ss = [snap(at(i), {"600000": row(9.9 if i < 6 else 9.7, main=-1e6 * i)}) for i in range(9)]
            self.assertEqual(len([e for e in feed_all(d, ss, cfg) if e["rule"] == "breakdown"]), n)

    def test_support_rebound(self):
        d = det(supports=[("MA60", 10.0)])
        ss = [snap(at(i), {"600000": row(10.0 + 0.02 * i, low=9.98, main=1e6 * i)}) for i in range(14)]
        ev = feed_all(d, ss, only(CFG, "support_rebound"))
        self.assertEqual([e["rule"] for e in ev], ["support_rebound"])

    def test_distribution_and_plunge_for_held(self):
        d = det(atr=4.0)
        cfg = only(CFG, "distribution", "plunge")
        ss = [snap(at(i), {"600000": row(10.0 if i < 16 else 10.0 - 0.1 * (i - 15), main=-1e6 * i, amount=1e8 + 3e6 * i)})
              for i in range(22)]
        rules = [e["rule"] for e in feed_all(d, ss, cfg)]
        self.assertIn("distribution", rules)
        self.assertIn("plunge", rules)                    # 阈值 max(1.5, 0.6×4)=2.4%；5 分钟跌 5% 才触发

    def test_drift_against_baseline_and_reset(self):
        d = det(atr=2.0)
        cfg = only(CFG, "drift")
        d.feed(snap(at(0), {"600000": row(10.0, pct=0.0)}), cfg)
        d.set_baseline(at(0))
        ev = feed_all(d, [snap(at(i), {"600000": row(10.3, pct=3.0)}) for i in (1, 2)], cfg)
        self.assertEqual([(e["rule"], e["side"]) for e in ev], [("drift", "buy")])
        d.set_baseline(at(2))                             # 分析之后基线更新：不再偏移
        self.assertEqual(feed_all(d, [snap(at(i), {"600000": row(10.3, pct=3.0)}) for i in (40, 41)], cfg), [])

    def test_limit_near_once_per_side(self):
        d = det()
        cfg = only(CFG, "limit_near")
        cfg["policy"]["cooldown_min"] = 0
        ss = [snap(at(i), {"600000": row(10.9, lu=11.0)}) for i in range(6)]
        self.assertEqual(len(feed_all(d, ss, cfg)), 1)

    def test_index_and_market_rules(self):
        d = det()
        cfg = only(CFG, "index_speed", "market_flow_turn", "breadth_shift")
        ss = [snap(at(i), indices={"sh000001": {"name": "上证指数", "price": 3600 * (1 + (0.001 * (i - 4) if i > 4 else 0)), "pct": 0.1}})
              for i in range(12)]
        ev = feed_all(d, ss, cfg)
        self.assertEqual([(e["code"], e["rule"], e["side"]) for e in ev], [("sh000001", "index_speed", "buy")])
        mk = [{"kind": "market", "at": C.iso(at(i)), "main_yi": v, "up_ratio": u, "errors": []}
              for i, v, u in ((0, -20.0, 40.0), (5, -10.0, 42.0), (10, 0.0, 45.0), (15, 45.0, 60.0))]
        d.feed(mk[0], cfg)
        d.set_baseline(at(0))
        ev = feed_all(d, mk[1:], cfg)
        self.assertEqual(sorted((e["rule"], e["side"]) for e in ev), [("breadth_shift", "buy"), ("market_flow_turn", "buy")])


class PolicyTest(unittest.TestCase):
    def fire(self, now, **kw):
        base = dict(last_analysis_at=t("10:00"), next_fixed=t("10:30"), signal_runs=0, busy=False, paused=False)
        base.update(kw)
        pend = kw.pop("pending", None) or [{"trigger": True, "name": "测试股", "label": "放量启动"}]
        base.pop("pending", None)
        return M.should_fire(now, CFG, pend, **base)

    def test_rules(self):
        self.assertTrue(self.fire(t("10:12"))[0])
        self.assertIn("不足 10 分钟", self.fire(t("10:05"))[1])
        self.assertIn("并入 10:30", self.fire(t("10:26"))[1])
        self.assertIn("正在运行", self.fire(t("10:12"), busy=True)[1])
        self.assertIn("暂停", self.fire(t("10:12"), paused=True)[1])
        self.assertIn("上限", self.fire(t("10:12"), signal_runs=12)[1])
        self.assertIn("时段", self.fire(t("11:29"), next_fixed=t("13:00"))[1])
        self.assertFalse(self.fire(t("10:12"), pending=[{"trigger": False, "name": "x", "label": "y"}])[0])


class MonitorStateTest(TempEnv):
    def start(self, mon, **kw):
        info = {"trade_date": DAY, "trading": True, "secs": {"600000": M.Sec("600000", "测试股", True)}, "samples": [], "events": [],
                "signal_runs": 0, "last_analysis_at": None}
        info.update(kw)
        mon.start_day(info)

    def test_flow_source_sticks_to_sina_after_fallback(self):
        mon = M.Monitor()
        self.start(mon)
        mon.feed(snap(at(0), {"600000": row(10.0, src="东方财富")}), CFG)
        self.assertIsNone(mon.flow_pref)
        mon.feed(snap(at(1), {"600000": row(10.0, src="新浪")}), CFG)
        mon.feed(snap(at(2), {"600000": row(10.0, src="东方财富")}), CFG)
        self.assertEqual(mon.flow_pref, "新浪")
        with mock.patch("fw.sources.capital.em_fund_flow_realtime") as em, \
                mock.patch("fw.sources.capital.sina_fund_flow_daily", return_value=[{"date": DAY, "main_net": 1.0, "super_net": 0.5}]):
            out = M._flows(["600000"], "新浪")
        em.assert_not_called()
        self.assertEqual(out[0]["source"], "新浪")

    def test_take_for_run_and_context(self):
        mon = M.Monitor()
        self.start(mon)
        mon.pending = [{"id": 1, "at": C.iso(at(3)), "code": "600000", "name": "测试股", "rule": "accumulation", "label": "价稳资金进（吸筹）",
                        "side": "buy", "trigger": True, "held": True, "price": 10.0, "msg": "近 15 分钟主力净流入 +1500 万"},
                       {"id": 2, "at": C.iso(at(4)), "code": "market", "name": "大盘", "rule": "breadth_shift", "label": "涨跌家数突变",
                        "side": "sell", "trigger": True, "held": None, "price": 3600.0, "msg": "上涨家数占比 -20"}]
        payload, ids = mon.take_for_run("signal", at(5))
        self.assertEqual((ids, mon.pending, mon.signal_runs, mon.last_analysis_at), ([1, 2], [], 1, at(5)))
        md, per, keys = M.context_lines(payload)
        self.assertIn("由盯盘信号触发", md[1])
        self.assertIn("[mon.market.breadth_shift]", "\n".join(md))
        self.assertIn("[mon.600000.accumulation]", per["600000"][0])
        self.assertEqual(keys, {"mon.market.breadth_shift", "mon.600000.accumulation"})

    def test_save_restore_and_evaluate(self):
        cfg = only(CFG, "accumulation")
        mon = M.Monitor()
        self.start(mon)
        events = []
        for i in range(47):        # 吸筹之后价格逐步上行（不再满足「价稳」，冷却结束后也不会重复）
            s = snap(at(i), {"600000": row(10.0 if i < 17 else 10.0 + 0.02 * (i - 16), main=i * 1e6, amount=1e8 + i * 3e6)})
            ev = mon.feed(s, cfg)
            M.save(DAY, s, ev)
            events += ev
        self.assertEqual(len(events), 1)
        self.assertTrue(events[0]["id"])
        with mock.patch("fw.flows.common.is_trading_day", return_value=(True, "交易日")):
            info = M.load_day(DAY)
        mon2 = M.Monitor()
        mon2.start_day(info)
        self.assertEqual(len(mon2.pending), 1)                       # 还没被分析带走 → 恢复为待处理
        self.assertEqual(mon2.pending[0]["label"], M.LABELS["accumulation"])   # label 不入库，恢复时补回
        ok, why = M.should_fire(at(30), cfg, mon2.pending, last_analysis_at=None, next_fixed=None,
                                signal_runs=0, busy=False, paused=False)
        self.assertEqual((ok, why), (True, f"测试股 {M.LABELS['accumulation']}"))   # 恢复的事件能直接拉起分析
        self.assertIn(("600000", "accumulation"), mon2.det.last_fire)  # 冷却也恢复，不会重放出重复事件
        self.assertEqual(len(mon2.det.hist["600000"]), len([x for x in range(47) if x >= 46 - M.KEEP_MIN]))
        out = M.evaluate(DAY)
        st = out["by_rule"]["accumulation"]
        self.assertEqual((out["evaluated"], st["n_30m"], st["hit_30m"]), (1, 1, 1))   # 吸筹后 30 分钟涨 2%


# ================================================================ daemon：插入盘中分析

CALLS = []
GATE = {}


async def fake_intraday(c):
    CALLS.append((c.trigger, c.run_id, c.params.get("monitor")))
    ev = GATE.get("intraday")
    if ev:
        await ev.wait()
    return {"ok": True}


class DaemonSignalTest(TempEnv):
    def setUp(self):
        super().setUp()
        CALLS.clear()
        GATE.clear()
        spec = S.JobSpec("intraday", S.INTRADAY_CRONS, "盘中", 60, 300, f"{__name__}:fake_intraday")
        self.ps = [mock.patch.dict(S.JOBS, {"intraday": spec}, clear=True), mock.patch("fw.agent.output.alert")]
        for p in self.ps:
            p.start()

    def tearDown(self):
        for p in reversed(self.ps):
            p.stop()
        super().tearDown()

    def daemon(self):
        from fw.daemon import Daemon
        d = Daemon(threads=2)
        d.monitor = M.Monitor()
        d.monitor.start_day({"trade_date": DAY, "trading": True, "secs": {}, "samples": [], "events": [], "signal_runs": 0,
                             "last_analysis_at": t("10:00")})
        d.monitor.pending = [{"at": C.iso(t("10:10")), "code": "600000", "name": "测试股", "rule": "volume_ignition", "label": "放量启动",
                              "side": "buy", "trigger": True, "held": True, "price": 10.0, "msg": "窗口量比 4"}]
        return d

    def test_signal_launches_intraday_with_events(self):
        async def go():
            d = self.daemon()
            with mock.patch.object(C, "now", return_value=t("10:12:30")):
                task = d.maybe_signal(CFG)
            self.assertIsNotNone(task)
            await task
        run = asyncio.run
        run(go())
        trig, rid, mon = CALLS[0]
        self.assertEqual((trig, rid), ("signal", "fw-intraday-202611271012-sig"))
        self.assertEqual((mon["trigger"], len(mon["events"]), mon["events"][0]["rule"]), ("signal", 1, "volume_ignition"))

    def test_merge_into_fixed_slot_then_cron_carries_events(self):
        async def go():
            d = self.daemon()
            with mock.patch.object(C, "now", return_value=t("10:27")):
                self.assertIsNone(d.maybe_signal(CFG))           # 距 10:30 不到 5 分钟：并入
            with mock.patch.object(C, "now", return_value=t("10:30:01")):
                await d._fire("intraday")
            return d
        d = asyncio.run(go())
        self.assertEqual(CALLS[0][0], "cron")
        self.assertEqual(len(CALLS[0][2]["events"]), 1)
        self.assertEqual(d.monitor.pending, [])

    def test_fixed_slot_covered_by_running_signal_run(self):
        async def go():
            d = self.daemon()
            GATE["intraday"] = asyncio.Event()
            with mock.patch.object(C, "now", return_value=t("10:24")):
                task = d.maybe_signal(CFG)
                await asyncio.sleep(0.05)
            with mock.patch.object(C, "now", return_value=t("10:30:01")), mock.patch("fw.daemon.sched_log") as log:
                await d._fire("intraday")
            GATE["intraday"].set()
            await task
            return log
        log = asyncio.run(go())
        self.assertEqual([c[0] for c in CALLS], ["signal"])
        self.assertIn("已由它覆盖", log.call_args.args[0])


if __name__ == "__main__":
    unittest.main()
