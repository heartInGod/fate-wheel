"""股票代码标注「名称[代码]」（fw.util.names.annotate）。"""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from fw.util import names as NM  # noqa: E402

N = {"159327": "半导体设备ETF万家", "159813": "半导体ETF鹏华", "605090": "九丰能源", "688019": "安集科技", "600236": "桂冠电力"}


def a(t):
    return NM.annotate(t, N)


class NamesTest(unittest.TestCase):
    def test_bare_and_with_name(self):
        self.assertEqual(a("159327 在 0.872 卖出"), "半导体设备ETF万家[159327] 在 0.872 卖出")
        self.assertEqual(a("🔴卖出 半导体设备ETF万家 159327 0.872~0.89"), "🔴卖出 半导体设备ETF万家[159327] 0.872~0.89")
        self.assertEqual(a("按与159813二选一"), "按与半导体ETF鹏华[159813]二选一")
        self.assertEqual(a("688019、603129 失败"), "安集科技[688019]、603129 失败")              # 查不到名称的不动
        self.assertEqual(a("九丰能源（605090）跌破"), "九丰能源[605090]跌破")
        self.assertEqual(a("605090 九丰能源 跌破"), "九丰能源[605090] 跌破")
        self.assertEqual(a("卖出 159327、买入 600236"), "卖出 半导体设备ETF万家[159327]、买入 桂冠电力[600236]")

    def test_untouched(self):
        for t in ("plan.605090.x1 未触发", "sig.159327.tech_levels", "已是 九丰能源[605090]", "token 入 159327 出 605090",
                  "卖出 600236 股", "日期 20261130", "价格 0.605090"):
            self.assertEqual(a(t), t)

    def test_idempotent(self):
        once = a("159327、605090 和 九丰能源 605090")
        self.assertEqual(a(once), once)

    def test_notify_send_annotates(self):
        from fw import notify as NT
        with mock.patch.object(NM, "name_map", return_value=N), \
                mock.patch.object(NT, "send_feishu", return_value=(True, "ok")) as sf:
            NT.send({"channel": "feishu"}, "卖出 159327")
            self.assertEqual(sf.call_args[0][1], "卖出 半导体设备ETF万家[159327]")


if __name__ == "__main__":
    unittest.main()
