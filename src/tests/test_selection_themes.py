"""周度选股四类线索（fw.selection_themes）：行业趋势排名、质量门槛、逐类判定。纯计算，不联网。"""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from fw import selection as SEL  # noqa: E402
from fw import selection_themes as TH  # noqa: E402

TC = TH.cfg({})
GOOD = {"period": "2026-09-30", "industry": "半导体", "np_yi": 5.0, "np_yoy": 25.0, "rev_yoy": 12.0}
U = {"pe_ttm": 35, "name": "测试"}


def m(**kw):
    base = {"weekly_return_pct": 1.0, "return_4w_pct": 5.0, "return_60d_pct": 10.0, "return_120d_pct": 15.0,
            "drop_from_120d_high_pct": -8.0, "position_in_60d_range_pct": 70.0, "vol_ratio_5_60": 1.1,
            "above_ma20": True, "above_ma60": True}
    return {**base, **kw}


def ids(tags):
    return [t["id"] for t in tags]


class ThemesTest(unittest.TestCase):
    def test_industry_trends_rank(self):
        ms = {f"a{i}": m(return_60d_pct=20 + i, return_120d_pct=30) for i in range(6)}
        ms.update({f"b{i}": m(return_60d_pct=-10, return_120d_pct=-5, above_ma60=False) for i in range(6)})
        ms["c0"] = m()                                                         # 只有 1 只的行业不排名
        ind = {**{k: "强" for k in ms if k[0] == "a"}, **{k: "弱" for k in ms if k[0] == "b"}, "c0": "小"}
        tr = TH.industry_trends(ms, ind, TC["strong_sector"])
        self.assertEqual(tr["strong"], ["强"])                                 # 60 日中位为负的不算强势
        self.assertEqual(tr["stats"]["强"]["rank"], 1)
        self.assertNotIn("小", tr["stats"])

    def test_quality(self):
        self.assertTrue(TH.quality(GOOD, U)[0])
        self.assertFalse(TH.quality({**GOOD, "np_yi": -1}, U)[0])               # 亏损
        self.assertFalse(TH.quality({**GOOD, "np_yoy": -40}, U)[0])             # 净利大幅下滑
        self.assertFalse(TH.quality(GOOD, {"pe_ttm": -3})[0])                   # PE 为负
        self.assertFalse(TH.quality(None, U)[0])

    def test_each_theme(self):
        tr = {"stats": {"半导体": {"rank": 1, "r60": 8.0, "r120": 20.0, "breadth_ma60": 70}}, "strong": ["半导体"], "n": 30}
        pol0 = {"industries": {}, "stocks": {}}
        self.assertEqual(ids(TH.tag("1", U, m(), GOOD, "半导体", tr, pol0, TC)), ["strong_sector"])
        self.assertEqual(ids(TH.tag("1", U, m(return_60d_pct=3), GOOD, "半导体", tr, pol0, TC)), [])      # 弱于行业中位
        over = m(drop_from_120d_high_pct=-40, position_in_60d_range_pct=15, weekly_return_pct=0.5, return_60d_pct=-20)
        self.assertEqual(ids(TH.tag("1", U, over, GOOD, "化工", tr, pol0, TC)), ["oversold"])
        self.assertEqual(ids(TH.tag("1", U, over, {**GOOD, "np_yoy": -5}, "化工", tr, pol0, TC)), [])     # 超跌要求净利不下滑
        senti = m(vol_ratio_5_60=2.5, weekly_return_pct=6, return_120d_pct=10)
        self.assertIn("sentiment", ids(TH.tag("1", U, senti, None, "化工", tr, pol0, TC)))               # 新情绪不要求质量
        self.assertEqual(ids(TH.tag("1", U, m(vol_ratio_5_60=2.5, weekly_return_pct=6, return_120d_pct=80),
                                    GOOD, "化工", tr, pol0, TC)), [])                                    # 已大涨不算低位启动
        pol = {"industries": {"风电设备": {"pts": 1.2, "latest": "2026-11-04", "why": "11-04 海上风电"}}, "stocks": {}}
        self.assertEqual(ids(TH.tag("1", U, m(), GOOD, "风电设备", tr, pol, TC, today="2026-11-30")), ["policy"])
        self.assertEqual(ids(TH.tag("1", U, m(), GOOD, "风电设备", tr, pol, TC, today="2027-03-01")), [])  # 政策过期

    def test_cfg_override_and_metrics(self):
        c = TH.cfg({"themes": {"only_themed": False, "oversold": {"max_drop_120d": -20}}})
        self.assertFalse(c["only_themed"])
        self.assertEqual(c["oversold"]["max_drop_120d"], -20)
        self.assertEqual(c["oversold"]["pe_max"], 60)                         # 未写的保持缺省
        rows = [{"date": f"d{i}", "close": 10 + i * 0.05, "high": 10.2 + i * 0.05, "low": 9.8 + i * 0.05,
                 "volume": 1000 if i < 125 else 3000} for i in range(130)]
        k = SEL.kline_metrics(rows)
        self.assertIsNotNone(k["return_120d_pct"])
        self.assertAlmostEqual(k["vol_ratio_5_60"], 3.0, places=1)


if __name__ == "__main__":
    unittest.main()
