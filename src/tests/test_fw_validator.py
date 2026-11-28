"""校验器：裁剪、拒绝、标记（第 5.5 节）。"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fw_testbase import TempEnv  # noqa: E402

from fw.agent import validator as V  # noqa: E402

LIMITS = {
    "002558": {"code": "002558", "held": True, "sleeve": "core", "price": 18.0, "limit_up": 19.8, "limit_down": 16.2, "lot": 100,
               "max_sell_qty": 1700, "max_buy_qty": 600, "max_buy_reason": "离目标仓位差额（整手）",
               "advisory": {"portfolio_risk": {"over_budget": True, "capacity_qty": 0}}},
    "562500": {"code": "562500", "held": True, "sleeve": "trade", "price": 1.1, "limit_up": 1.21, "limit_down": 0.99, "lot": 100,
               "max_sell_qty": 12300, "max_buy_qty": 0, "max_buy_reason": "交易仓超预算 26973 元：只卖不买（做T 不受影响）", "advisory": {}},
    "688001": {"code": "688001", "held": True, "sleeve": "trade", "price": 50.0, "limit_up": 60, "limit_down": 40, "lot": 200,
               "max_sell_qty": 350, "max_buy_qty": 1000, "max_buy_reason": "x", "advisory": {}},
}
INDEX = ["core.002558", "core.002558.below_ma20", "regime.market", "level.562500"]


def act(**kw):
    a = {"code": "002558", "action": "buy", "qty": 100, "zone": [17.8, 18.0], "back_zone": None, "valid_until": None,
         "confidence": "low", "reason": "r", "evidence": ["core.002558.below_ma20"], "vs_system": "na", "override_reason": None}
    a.update(kw)
    return a


def run(*acts, sent=()):
    return V.check({"actions": list(acts)}, LIMITS, INDEX, sent)


class ValidatorTest(TempEnv):
    def test_buy_clipped_to_limit_and_lot(self):
        r = run(act(qty=1050))
        a = r.actions[0]
        self.assertEqual((a["validation"], a["qty"], a["qty_before_clip"]), ("clipped", 600, 1050))
        self.assertTrue(r.accepted)

    def test_risk_over_budget_is_flag_not_clip(self):
        a = run(act(qty=300, reason="回踩支撑")).actions[0]
        self.assertEqual(a["qty"], 300)
        self.assertIn("risk_over_budget", a["flags"])
        self.assertIn("risk_unacknowledged", a["flags"])
        a2 = run(act(qty=300, reason="组合风险超预算，但空间足够，仍买一半")).actions[0]
        self.assertNotIn("risk_unacknowledged", a2["flags"])

    def test_trade_over_budget_buy_rejected(self):
        r = run(act(code="562500", qty=1000, zone=[1.09, 1.1], evidence=["level.562500"]))
        self.assertEqual(r.actions[0]["validation"], "rejected")
        self.assertFalse(r.accepted)
        self.assertTrue(r.feedback)

    def test_t_pair_allowed_when_trade_over_budget(self):
        r = run(act(code="562500", action="t_pair", qty=1000, zone=[1.12, 1.13], back_zone=[1.08, 1.09]))
        self.assertEqual(r.actions[0]["validation"], "pass")

    def test_t_pair_requires_back_zone_and_no_overlap(self):
        self.assertEqual(run(act(action="t_pair", qty=500, zone=[18.2, 18.4])).actions[0]["validation"], "rejected")
        self.assertEqual(run(act(action="t_pair", qty=500, zone=[18.0, 18.4], back_zone=[18.2, 18.3])).actions[0]["validation"], "rejected")

    def test_zone_out_of_limit_rejected(self):
        self.assertEqual(run(act(zone=[19.5, 20.0])).actions[0]["validation"], "rejected")
        self.assertEqual(run(act(zone=[15.0, 15.2])).actions[0]["validation"], "rejected")

    def test_sell_clip_and_odd_lot_when_all(self):
        a = run(act(code="688001", action="sell", qty=500, zone=[50, 51])).actions[0]
        self.assertEqual((a["validation"], a["qty"]), ("clipped", 350))      # 全部可卖允许零股
        a2 = run(act(code="688001", action="sell", qty=300, zone=[50, 51])).actions[0]
        self.assertEqual((a2["validation"], a2["qty"]), ("clipped", 200))     # 非全部 → 整手 200

    def test_unknown_code_rejected(self):
        self.assertEqual(run(act(code="600000")).actions[0]["validation"], "rejected")

    def test_evidence_check(self):
        a = run(act(evidence=["core.002558.below_ma20", "regime.market=strong", "made.up"])).actions[0]
        self.assertIn("unverified_evidence", a["flags"])
        a2 = run(act(evidence=["core.002558.zone_buy"])).actions[0]   # core.002558 前缀存在
        self.assertNotIn("unverified_evidence", a2["flags"])

    def test_direction_conflict_needs_override_reason(self):
        sent = [{"code": "002558", "action": "sell"}]
        self.assertEqual(run(act(), sent=sent).actions[0]["validation"], "rejected")
        self.assertEqual(run(act(override_reason="盘中放量突破，改判"), sent=sent).actions[0]["validation"], "pass")

    def test_override_requires_reason(self):
        self.assertEqual(run(act(vs_system="override")).actions[0]["validation"], "rejected")

    def test_hold_qty_zeroed(self):
        a = run(act(action="hold", qty=300, zone=None)).actions[0]
        self.assertEqual((a["validation"], a["qty"]), ("pass", 0))

    def test_buy_limit_zero_downgrades_to_watch(self):
        lim = dict(LIMITS)
        lim["002558"] = {**LIMITS["002558"], "max_buy_qty": 0, "max_buy_reason": "风险契约暂停加仓"}
        a = V.check({"actions": [act(qty=300)]}, lim, INDEX).actions[0]
        self.assertEqual((a["action"], a["qty"], a["validation"]), ("watch", 0, "clipped"))

    def test_thesis_update_unknown_premise_dropped(self):
        th = {"002558": {"premises": [{"id": "P1"}]}}
        r = V.check({"actions": [], "thesis_updates": [
            {"code": "002558", "premise_id": "P1", "status": "成立", "evidence": "e"},
            {"code": "002558", "premise_id": "P9", "status": "成立", "evidence": "e"}]}, LIMITS, INDEX, (), th)
        self.assertEqual([u["premise_id"] for u in r.thesis_updates], ["P1"])
        self.assertEqual(len(r.dropped_updates), 1)


if __name__ == "__main__":
    unittest.main()
