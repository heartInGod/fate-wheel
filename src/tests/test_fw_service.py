"""fw start / stop / view：只测分派与启停顺序（systemctl 全部 mock，不动真实服务）。"""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from fw import service as S  # noqa: E402


class FakeSystemd:
    """按 systemctl 动作维护各单元的运行状态。"""

    def __init__(self, active=()):
        self.state = {u: u in active for u in (S.SERVER, S.WORKER, S.WEB)}
        self.calls = []

    def systemctl(self, verb, unit):
        self.calls.append((verb, unit))
        self.state[unit] = verb in ("start", "restart")
        return 0

    def patches(self):
        return [mock.patch.object(S, "is_active", side_effect=lambda u: self.state.get(u, False)),
                mock.patch.object(S, "_systemctl", side_effect=self.systemctl),
                mock.patch.object(S, "installed", return_value=True),
                mock.patch.object(S, "server_healthy", return_value=True),
                mock.patch.object(S, "running_flows", return_value=[]),
                mock.patch.object(S, "status_line", return_value="")]


def run(fake, fn):
    ps = fake.patches()
    for p in ps:
        p.start()
    try:
        return fn()
    finally:
        for p in reversed(ps):
            p.stop()


class ServiceTest(unittest.TestCase):
    def test_start_when_stopped_and_restart_when_running(self):
        f = FakeSystemd()
        self.assertEqual(run(f, S.start), 0)
        self.assertEqual(f.calls, [("start", S.SERVER), ("start", S.WORKER), ("start", S.WEB)])
        f = FakeSystemd(active=(S.SERVER, S.WORKER, S.WEB))
        self.assertEqual(run(f, S.start), 0)
        self.assertEqual(f.calls, [("restart", S.SERVER), ("restart", S.WORKER), ("restart", S.WEB)])

    def test_restart_backend_leaves_web_alone(self):
        f = FakeSystemd(active=(S.SERVER, S.WORKER, S.WEB))
        self.assertEqual(run(f, S.restart_backend), 0)
        self.assertEqual(f.calls, [("restart", S.SERVER), ("restart", S.WORKER)])

    def test_stop_order_and_noop(self):
        f = FakeSystemd(active=(S.SERVER, S.WORKER, S.WEB))
        self.assertEqual(run(f, S.stop), 0)
        self.assertEqual(f.calls, [("stop", S.WEB), ("stop", S.WORKER), ("stop", S.SERVER)])
        f = FakeSystemd()
        self.assertEqual(run(f, S.stop), 0)
        self.assertEqual(f.calls, [])

    def test_dispatch(self):
        with mock.patch.object(S, "view", return_value=0) as v:
            S.main(["view"])
            v.assert_called_once_with()
        self.assertEqual(S.main(["nope"]), 2)

    def test_view_needs_web(self):
        f = FakeSystemd()
        with mock.patch.object(S, "_open") as op:
            self.assertEqual(run(f, S.view), 1)
            op.assert_not_called()
        f = FakeSystemd(active=(S.WEB,))
        with mock.patch.object(S, "_open", return_value=True) as op:
            self.assertEqual(run(f, S.view), 0)
            self.assertTrue(op.call_args[0][0].startswith("http://localhost:"))


if __name__ == "__main__":
    unittest.main()
