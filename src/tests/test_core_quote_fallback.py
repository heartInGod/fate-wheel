"""长线复查行情回退：东财 push2 不可用时走腾讯 + 东财数据中心。"""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from fw.engine import core_value as cv  # noqa: E402
from fw.engine import etf_value as ev  # noqa: E402
from fw.sources._http import DataSourceError  # noqa: E402

TQ = [{"code": "000792", "name": "盐湖股份", "price": 22.9, "pe_ttm": 9.53, "pb": 2.39, "total_mv_yi": 1211.77},
      {"code": "688578", "error": "无行情"}]


def _boom(*a, **k):
    raise DataSourceError("Remote end closed connection")


class CoreQuoteFallback(unittest.TestCase):
    def test_push2_down_uses_tencent_and_datacenter(self):
        notes = []
        dc = [{"SECURITY_CODE": "000792", "REPORT_DATE": "2026-09-30", "ZCFZL": 13.467},
              {"SECURITY_CODE": "000792", "REPORT_DATE": "2026-06-30", "ZCFZL": 14.0}]
        with mock.patch.object(cv, "http_json", _boom), \
                mock.patch("fw.sources.quotes.realtime_quotes", return_value=TQ), \
                mock.patch.object(cv.ih, "periods", return_value=(None, None, "2026-09-30", None)), \
                mock.patch.object(cv.ih, "fetch_period", return_value={"000792": [1, 2, "农化制品"]}), \
                mock.patch.object(cv, "_dc", return_value=dc):
            q = cv.fetch_quotes(["000792", "688578"], notes=notes)
        self.assertEqual(set(q), {"000792"})
        x = q["000792"]
        self.assertEqual((x["price"], x["pe_ttm"], x["pb"], x["industry"], x["debt_pct"]), (22.9, 9.53, 2.39, "农化制品", 13.47))
        self.assertAlmostEqual(x["cap_yi"], 1211.77)
        self.assertEqual(len(notes), 1)
        self.assertIn("腾讯", notes[0])

    def test_both_down_raises(self):
        with mock.patch.object(cv, "http_json", _boom), mock.patch("fw.sources.quotes.realtime_quotes", side_effect=DataSourceError("x")):
            with self.assertRaises(DataSourceError):
                cv.fetch_quotes(["000792"])

    def test_etf_meta_push2_down(self):
        rows = [{"code": "159659", "name": "纳指100ETF", "price": 2.312, "amount_wan": 12345.6, "total_mv_yi": 88.04}]
        with mock.patch.object(ev, "http_json", _boom), mock.patch("fw.sources.quotes.realtime_quotes", return_value=rows), \
                mock.patch.object(ev, "http_get", _boom):
            m = ev.fetch_meta(["159659"])["159659"]
        self.assertEqual((m["price"], m["amount_wan"], m["scale_yi"], m["source"]), (2.312, 12346, 88.0, "tencent"))


if __name__ == "__main__":
    unittest.main()
