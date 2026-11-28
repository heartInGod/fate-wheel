#!/usr/bin/env python3
import os as _os, sys as _sys
_root = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
_sys.path.insert(0, _root)
_sys.path.insert(0, _os.path.join(_root, "common"))
from paths import setup_sys_path as _ssp; _ssp()
"""系统调度（sched.py）的离线单元测试：全部在临时目录里跑，不联网、不碰真实 cache/ logs/ data/。"""
import contextlib
import datetime
import io
import json
import os
import tempfile
import threading
import time
import unittest

import syssched as sc  # noqa: E402  src/agent/syssched.py（不叫 sched.py：会遮住标准库 sched）


class SchedTestBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self._saved = {k: getattr(sc, k) for k in ("CACHE", "SCHED_DIR", "SIG_DIR", "_sub", "_log",
                                                   "_archive_from_cache")}
        sc.CACHE = self.tmp
        sc.SCHED_DIR = os.path.join(self.tmp, "sched")
        sc.SIG_DIR = os.path.join(self.tmp, "signals")
        os.makedirs(sc.SIG_DIR)
        sc._log = lambda msg: None
        sc._archive_from_cache = lambda mode, slot: None
        self.calls = []

    def tearDown(self):
        for k, v in self._saved.items():
            setattr(sc, k, v)

    def stub(self, table):
        """_sub 桩：按第一个参数返回 (rc, out, err)，并记录调用。"""
        def _sub(args, timeout):
            self.calls.append(args[0])
            return table[args[0]]
        sc._sub = _sub

    def capture(self, fn, *a, **kw):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = fn(*a, **kw)
        return rc, buf.getvalue()


class TestFresh(SchedTestBase):
    def test_fresh_window(self):
        p = os.path.join(self.tmp, "x.json")
        open(p, "w").close()
        self.assertTrue(sc.fresh(p, 300))
        old = time.time() - 600
        os.utime(p, (old, old))
        self.assertFalse(sc.fresh(p, 300))
        self.assertFalse(sc.fresh(os.path.join(self.tmp, "missing.json"), 300))

    def test_yesterday_never_fresh(self):
        p = os.path.join(self.tmp, "y.json")
        open(p, "w").close()
        y = time.time() - 86400
        os.utime(p, (y, y))
        self.assertFalse(sc.fresh(p, 10 ** 9))


class TestEnsureSnapshot(SchedTestBase):
    def test_reuse_fresh_without_fetch(self):
        with open(sc.snapshot_file("intraday"), "w", encoding="utf-8") as f:
            f.write('{"market": {"now": "x"}}')
        self.stub({})  # 一旦调用 fetch 就 KeyError
        rc, out = self.capture(sc.ensure_snapshot, "intraday")
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out), {"market": {"now": "x"}})
        self.assertEqual(self.calls, [])

    def test_stale_triggers_fetch(self):
        p = sc.snapshot_file("premarket")
        with open(p, "w") as f:
            f.write("{}")
        old = time.time() - 4000
        os.utime(p, (old, old))
        self.stub({"fetch": (0, '{"fresh": true}', "")})
        rc, out = self.capture(sc.ensure_snapshot, "premarket")
        self.assertEqual((rc, self.calls), (0, ["fetch"]))
        self.assertIn('"fresh": true', out)

    def test_waits_for_running_collector(self):
        """系统采集持锁期间写出新快照，ensure 等锁后直接复用，不再自己抓。"""
        self.stub({})
        got = threading.Event()

        def collector():
            with sc.lock("fetch"):
                got.set()
                time.sleep(2.5)
                with open(sc.snapshot_file("intraday"), "w") as f:
                    f.write('{"by": "system"}')
        t = threading.Thread(target=collector)
        t.start()
        got.wait(5)
        rc, out = self.capture(sc.ensure_snapshot, "intraday")
        t.join()
        self.assertEqual((rc, self.calls), (0, []))
        self.assertEqual(json.loads(out), {"by": "system"})

    def test_lock_timeout(self):
        with sc.lock("fetch"):
            done = {}

            def other():
                try:
                    with sc.lock("fetch", wait=1):
                        done["ok"] = True
                except TimeoutError:
                    done["timeout"] = True
            t = threading.Thread(target=other)
            t.start()
            t.join(10)
        self.assertEqual(done, {"timeout": True})


class TestClose(SchedTestBase):
    DAY = "20261126"

    def ok_table(self, eval_out="评估完成"):
        return {"evaluate": (0, eval_out, ""),
                "calibrate": (0, "...\n## 摘要（复盘消息用）\n明日震荡；t_amp_k 1.10→1.15\n", ""),
                "dashboard": (0, "", "")}

    def test_run_close_ok_and_reusable(self):
        self.stub(self.ok_table())
        rc, text = sc.run_close(self.DAY)
        self.assertEqual(rc, 0)
        self.assertEqual(self.calls, ["evaluate", "calibrate", "dashboard"])
        st = sc.load_status(self.DAY)["close"]
        self.assertEqual(st["status"], "ok")
        self.assertEqual(st["calibrate_summary"], "明日震荡；t_amp_k 1.10→1.15")
        self.assertTrue(sc.close_reusable(self.DAY)[0])

    def test_new_signal_invalidates_and_skips_calibrate(self):
        self.stub(self.ok_table())
        sc.run_close(self.DAY)
        sig = os.path.join(sc.SIG_DIR, f"{self.DAY}.jsonl")
        with open(sig, "w") as f:
            f.write("{}\n")
        later = time.time() + 5
        os.utime(sig, (later, later))
        ok, why = sc.close_reusable(self.DAY)
        self.assertFalse(ok)
        self.assertIn("新的信号", why)
        self.calls.clear()
        sc._today = lambda: self.DAY
        try:
            rc, out = self.capture(sc.ensure_close, self.DAY)
        finally:
            sc._today = self._saved_today
        self.assertEqual(rc, 0)
        self.assertEqual(self.calls, ["evaluate", "dashboard"])  # calibrate 今天已成功 → 不重跑
        self.assertIn("今天已校准成功", out)
        self.assertIn("t_amp_k 1.10→1.15", out)

    def test_ensure_close_reuses_without_running(self):
        self.stub(self.ok_table())
        sc.run_close(self.DAY)
        self.calls.clear()
        rc, out = self.capture(sc.ensure_close, self.DAY)
        self.assertEqual((rc, self.calls), (0, []))
        self.assertIn("复用系统", out)
        self.assertIn("== evaluate ==", out)

    def test_non_trading_day_skips_calibrate(self):
        t = self.ok_table(eval_out=f"{self.DAY} 非交易日，跳过评估")
        self.stub(t)
        rc, text = sc.run_close(self.DAY)
        self.assertEqual(rc, 0)
        self.assertEqual(self.calls, ["evaluate", "dashboard"])
        self.assertTrue(sc.load_status(self.DAY)["close"]["non_trading"])
        self.assertIn("非交易日", text)

    def test_evaluate_failure_marks_failed(self):
        t = self.ok_table()
        t["evaluate"] = (1, "", "Traceback ...")
        self.stub(t)
        rc, _ = sc.run_close(self.DAY)
        self.assertEqual(rc, 1)
        self.assertEqual(sc.load_status(self.DAY)["close"]["status"], "failed")
        self.assertFalse(sc.close_reusable(self.DAY)[0])

    def setUp(self):
        super().setUp()
        self._saved_today = sc._today


class TestJobsFile(unittest.TestCase):
    def test_jobs_cover_every_intraday_slot(self):
        """jobs.json 的触发时刻经 collect_snapshot.match_slot 映射后，正好覆盖切换日之后的全部盘中/盘前时点，
        且每次都在时点之前触发（不会把晚到的数据记成早一档）。"""
        import collect_snapshot as cs
        day = getattr(cs, "SLOT_SWITCH_DAY", "20261127")
        with open(sc.JOBS_FILE, encoding="utf-8") as f:
            jobs = json.load(f)["jobs"]
        hit = set()
        for j in jobs:
            if j["job"] not in ("snapshot", "premarket"):
                continue
            h, m = map(int, j["at"].split(":"))
            start = h * 60 + m
            end = start
            if j.get("every_min"):
                uh, um = map(int, j["until"].split(":"))
                end = uh * 60 + um
            for cur in range(start, end + 1, j.get("every_min") or 1):
                if j["job"] == "premarket":
                    hit.add(sc.SLOT_OF_MODE["premarket"])
                else:
                    r = cs.match_slot(cur, day)
                    self.assertIsNotNone(r, f"{cur // 60:02d}:{cur % 60:02d} 匹配不到时点")
                    self.assertEqual(r[0][0], 0, f"{cur // 60:02d}:{cur % 60:02d} 应在时点之前触发")
                    self.assertNotIn(r[1], hit, f"{r[1]} 被重复采集")
                    hit.add(r[1])
        self.assertEqual(hit, {s for s, _ in cs.slots_for(day)})


if __name__ == "__main__":
    unittest.main(verbosity=2)
