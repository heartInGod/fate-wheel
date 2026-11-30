"""fate-wheel start / stop / view：只测分派与启停顺序（systemctl 全部 mock，不动真实服务）。"""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from fw import service as S  # noqa: E402


class ServiceTest(unittest.TestCase):
    def run_start(self, active):
        calls = []
        with mock.patch.object(S, "is_active", side_effect=lambda u: active or bool(calls)), \
             mock.patch.object(S, "_systemctl", side_effect=lambda *a: calls.append(a) or 0), \
             mock.patch.object(S, "server_healthy", return_value=True), \
             mock.patch.object(S, "running_flows", return_value=[]), \
             mock.patch.object(S, "status_line", return_value=""):
            self.assertEqual(S.start(), 0)
        return calls

    def test_start_when_stopped_and_restart_when_running(self):
        self.assertEqual(self.run_start(False), [("start", S.SERVER), ("start", S.WORKER)])
        self.assertEqual(self.run_start(True), [("restart", S.SERVER), ("restart", S.WORKER)])

    def test_stop_order_and_noop(self):
        calls = []
        with mock.patch.object(S, "is_active", return_value=True), \
             mock.patch.object(S, "_systemctl", side_effect=lambda *a: calls.append(a) or 0), \
             mock.patch.object(S, "running_flows", return_value=[]), \
             mock.patch.object(S, "status_line", return_value=""):
            self.assertEqual(S.stop(), 0)
        self.assertEqual(calls, [("stop", S.WORKER), ("stop", S.SERVER)])
        with mock.patch.object(S, "is_active", return_value=False), mock.patch.object(S, "_systemctl") as sc:
            self.assertEqual(S.stop(), 0)
            sc.assert_not_called()

    def test_dispatch(self):
        with mock.patch.object(S, "view", return_value=0) as v:
            S.main(["view", "--no-refresh"])
            v.assert_called_once_with(refresh=False)
        self.assertEqual(S.main(["nope"]), 2)


if __name__ == "__main__":
    unittest.main()
