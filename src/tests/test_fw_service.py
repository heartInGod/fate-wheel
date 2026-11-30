"""fw start / stop / view：只测分派、启停与健康检查判断（systemctl 与健康检查全部 mock，不动真实服务）。"""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from fw import service as S  # noqa: E402


class FakeSystemd:
    """维护 fw-daemon 单元的运行状态；健康检查跟随单元状态。"""

    def __init__(self, active=False, healthy=True):
        self.active, self.healthy, self.calls = active, healthy, []

    def systemctl(self, verb, unit):
        self.calls.append((verb, unit))
        self.active = verb in ("start", "restart")
        return 0

    def patches(self):
        return [mock.patch.object(S, "is_active", side_effect=lambda u=S.DAEMON: self.active),
                mock.patch.object(S, "_systemctl", side_effect=self.systemctl),
                mock.patch.object(S, "installed", return_value=True),
                mock.patch.object(S, "health", side_effect=lambda timeout=3: {"pid": 1, "scheduler": True}
                                  if self.active and self.healthy else None),
                mock.patch.object(S, "running_flows", return_value=[]),
                mock.patch.object(S, "_wait", side_effect=lambda pred, s: pred())]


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
        self.assertEqual(f.calls, [("start", S.DAEMON)])
        f = FakeSystemd(active=True)
        self.assertEqual(run(f, S.start), 0)
        self.assertEqual(f.calls, [("restart", S.DAEMON)])

    def test_start_fails_without_health(self):
        f = FakeSystemd(healthy=False)
        self.assertEqual(run(f, S.start), 1)

    def test_stop_and_noop(self):
        f = FakeSystemd(active=True)
        self.assertEqual(run(f, S.stop), 0)
        self.assertEqual(f.calls, [("stop", S.DAEMON)])
        f = FakeSystemd()
        self.assertEqual(run(f, S.stop), 0)
        self.assertEqual(f.calls, [])

    def test_dispatch(self):
        with mock.patch.object(S, "view", return_value=0) as v:
            S.main(["view"])
            v.assert_called_once_with()
        self.assertEqual(S.main(["nope"]), 2)

    def test_view_needs_health(self):
        f = FakeSystemd()
        with mock.patch.object(S, "_open") as op:
            self.assertEqual(run(f, S.view), 1)
            op.assert_not_called()
        f = FakeSystemd(active=True)
        with mock.patch.object(S, "_open", return_value=True) as op:
            self.assertEqual(run(f, S.view), 0)
            self.assertTrue(op.call_args[0][0].startswith("http://localhost:"))


if __name__ == "__main__":
    unittest.main()
