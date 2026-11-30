"""分行业资金变化（fw.sources.sector_flow 的计算部分、market.sector_flow 信号卡、分组配置校验）。不联网。"""
import datetime as dt
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from fw.sources import sector_flow as SF  # noqa: E402


def ser(vals, start=1):
    return [(f"2026-11-{start + i:02d}", v) for i, v in enumerate(vals)]


class SectorFlowTest(unittest.TestCase):
    def test_states(self):
        self.assertEqual(SF.metrics(ser([-5] * 5 + [3] * 5))["state"], "由出转入")
        self.assertEqual(SF.metrics(ser([4] * 5 + [-2] * 5))["state"], "由入转出")
        self.assertEqual(SF.metrics(ser([2] * 5 + [6] * 5))["state"], "加速流入")
        self.assertEqual(SF.metrics(ser([5] * 5 + [5] * 5))["state"], "持续流入")
        self.assertEqual(SF.metrics(ser([-2] * 5 + [-6] * 5))["state"], "加速流出")
        m = SF.metrics(ser([1, 2, -1, 3, 4, 5, -2, 1, 1, 2]))
        self.assertEqual((m["s5_yi"], m["p5_yi"], m["streak"], m["today_yi"]), (7, 9, 3, 2))
        self.assertIsNone(SF.metrics(ser([1, 2, 3])))                      # 不足 6 天不算

    def test_series_today(self):
        hist = [{"date": "2026-11-27", "net_yi": 3.0}, {"date": "2026-11-30", "net_yi": 9.0}]
        rt = {"net_yi": 5.0}
        self.assertEqual(SF._series(hist[:1], rt, "2026-11-30", True)[-1], ("2026-11-30", 5.0))     # 盘中用实时
        self.assertEqual(SF._series(hist, rt, "2026-11-30", True)[-1], ("2026-11-30", 9.0))         # 历史已有当天就用历史
        self.assertEqual(SF._series(hist[:1], rt, "2026-11-30", False)[-1], ("2026-11-27", 3.0))    # 开盘前不用实时

    def test_group_sum_aligns_dates(self):
        s = SF._sum_series([ser([1, 2, 3]), ser([10, 20])])
        self.assertEqual(s, [("2026-11-01", 11), ("2026-11-02", 22)])

    def test_summary_offline(self):
        rt = {"电子器件": {"category": "a", "net_yi": 8.0}, "电子信息": {"category": "b", "net_yi": -1.0}}
        hist = {"a": [{"date": f"2026-11-{d:02d}", "net_yi": v} for d, v in zip(range(16, 28), [-3] * 7 + [5] * 5)],
                "b": [{"date": f"2026-11-{d:02d}", "net_yi": 1.0} for d in range(16, 28)]}
        with mock.patch.object(SF, "realtime", side_effect=lambda k: rt), \
                mock.patch.object(SF, "history", side_effect=lambda c, today=None: hist[c]), \
                mock.patch.object(SF, "groups_cfg", return_value=[{"name": "电子与半导体", "industries": ["电子器件", "电子信息"]},
                                                                  {"name": "错名", "industries": ["不存在"]}]), \
                mock.patch.object(SF, "_trading_today", return_value=True):
            d = SF.summary(now=dt.datetime(2026, 11, 30, 10, 0))
        self.assertTrue(d["live"])
        self.assertEqual(d["date"], "2026-11-30")
        self.assertEqual([x["name"] for x in d["industries"]], ["电子器件", "电子信息"])
        g = d["groups"][0]
        self.assertEqual(g["today_yi"], 7.0)
        self.assertIn("找不到板块 不存在", "；".join(d["errors"]))

    def test_lens_cards_and_direction(self):
        from fw.signals import lenses as LZ
        from fw.signals import registry as RG
        entry = RG.by_id()["market.sector_flow"]
        sf = {"date": "2026-11-30", "live": True, "industries": [
            {"name": "电子器件", "today_yi": 8, "s5_yi": 50, "p5_yi": -10, "s20_yi": 80, "streak": 3, "state": "由出转入", "rank5": 1, "rank5_week_ago": 5}],
              "top_in": ["电子器件"], "top_out": [], "turning": ["电子器件"],
              "groups": [{"name": "电子与半导体", "members": ["电子器件"], "today_yi": 8, "s5_yi": 50, "p5_yi": -10, "s20_yi": 80,
                          "streak": 3, "state": "由出转入", "daily": []},
                         {"name": "金融", "members": ["金融行业"], "today_yi": 0.1, "s5_yi": 1, "p5_yi": 2, "s20_yi": 3,
                          "streak": 1, "state": "持续流入", "daily": []}]}
        ctx = mock.Mock(snap={"sector_flows": sf}, as_of="2026-11-30T10:00:00")
        cards = LZ.LENSES["market.sector_flow"](ctx, entry) if hasattr(LZ, "LENSES") else None
        if cards is None:
            from fw.signals.lenses import market_sector_flow
            cards = market_sector_flow(ctx, entry)
        by = {c["code"]: c for c in cards}
        self.assertIn(None, by)
        self.assertEqual(by["grp:电子与半导体"]["direction"], "positive")
        self.assertEqual(by["grp:金融"]["direction"], "neutral")                   # 量小记平淡，避免来回翻转
        self.assertIn("由出转入", by[None]["summary"])

    def test_groups_config_check(self):
        from fw import webapp as W
        W._v_sector_groups({"groups": [{"name": "a", "industries": ["电子器件"]}]}, None)
        for bad in ({"groups": []}, {"groups": [{"name": "a", "industries": ["x"], "concepts": ["y"]}]},
                    {"groups": [{"name": "a", "industries": ["x"]}, {"name": "a", "concepts": ["y"]}]}):
            with self.assertRaises(ValueError):
                W._v_sector_groups(bad, None)


if __name__ == "__main__":
    unittest.main()
