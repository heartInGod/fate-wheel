"""单进程后台：Runner（依赖并发 / 重试退避 / 超时 / 降级 / 并发闸）、调度表、命令队列、daemon（补偿 / 防重入 / 暂停）、
盘前重启后只补跑决策、decide 重试切备用模型。全部离线，作业用假函数，fw.db 用临时库。"""
import asyncio
import datetime as dt
import json
import os
import sys
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fw_testbase import TempEnv  # noqa: E402

from fw import common as C  # noqa: E402
from fw import control  # noqa: E402
from fw.flows import runner as R  # noqa: E402
from fw.flows import schedule as S  # noqa: E402
from fw.flows.runner import RunContext, StepSpec  # noqa: E402


def t(s):
    return dt.datetime.fromisoformat(s).replace(tzinfo=C.TZ)


def ctx(job="j", run_id="r1", **kw):
    return RunContext(job=job, run_id=run_id, scheduled_at=t("2026-11-27T10:00"), trade_date="2026-11-27", **kw)


def steps(run_id):
    from fw.store import db
    with db.session() as conn:
        return db.rows(conn, "SELECT step, attempt, status, error FROM job_steps WHERE run_id=? ORDER BY step, attempt", (run_id,))


def run(coro):
    return asyncio.run(coro)


# ================================================================ Runner

class RunnerTest(TempEnv):
    def test_parallel_and_dependencies(self):
        def slow(name):
            def f(c, r):
                time.sleep(0.5)
                return name
            return f
        specs = [StepSpec("a", slow("A"), 5), StepSpec("b", slow("B"), 5),
                 StepSpec("c", lambda c, r: r["a"] + r["b"], 5, depends_on=("a", "b"))]
        t0 = time.time()
        out = run(R.run(specs, ctx()))
        self.assertEqual(out["c"], "AB")
        self.assertLess(time.time() - t0, 0.85)                       # a、b 并发
        self.assertEqual({s["status"] for s in steps("r1")}, {"completed"})

    def test_retry_with_attempt_and_delay(self):
        seen = []

        def flaky(c, r):
            seen.append(c.attempt)
            if c.attempt < 3:
                raise RuntimeError("boom")
            return "ok"
        out = run(R.run([StepSpec("x", flaky, 5, retries=2, delays=(0.01,))], ctx()))
        self.assertEqual((out["x"], seen), ("ok", [1, 2, 3]))
        self.assertEqual([(s["attempt"], s["status"]) for s in steps("r1")], [(1, "failed"), (2, "failed"), (3, "completed")])

    def test_timeout_fails_and_records(self):
        with self.assertRaises(R.StepFailed) as cm:
            run(R.run([StepSpec("slow", lambda c, r: time.sleep(1.5), 0.2)], ctx()))
        self.assertIn("超时", cm.exception.error)
        self.assertEqual(steps("r1")[0]["status"], "timeout")

    def test_optional_degrades_required_skips_downstream(self):
        def bad(c, r):
            raise ValueError("缺数据")
        specs = [StepSpec("research", bad, 5, optional=True),
                 StepSpec("after_research", lambda c, r: r["research"], 5, depends_on=("research",)),
                 StepSpec("gate", bad, 5),
                 StepSpec("ctx", lambda c, r: "x", 5, depends_on=("gate",)),
                 StepSpec("decide", lambda c, r: "y", 5, depends_on=("ctx",)),
                 StepSpec("side", lambda c, r: "s", 5)]
        with self.assertRaises(R.StepFailed) as cm:
            run(R.run(specs, ctx()))
        self.assertEqual(cm.exception.step, "gate")
        st = {(s["step"], s["status"]) for s in steps("r1")}
        self.assertIn(("ctx", "skipped"), st)
        self.assertIn(("decide", "skipped"), st)                    # 下游的下游也不执行
        self.assertIn(("side", "completed"), st)                    # 无关步骤照常跑完
        self.assertIn(("after_research", "completed"), st)          # 可选步骤失败只降级

    def test_net_gate_serializes(self):
        active, peak, lock = [0], [0], threading.Lock()

        def net(c, r):
            with lock:
                active[0] += 1
                peak[0] = max(peak[0], active[0])
            time.sleep(0.15)
            with lock:
                active[0] -= 1
            return 1
        run(R.run([StepSpec(f"n{i}", net, 5, net=True) for i in range(3)] + [StepSpec("free", net, 5)], ctx()))
        self.assertEqual(peak[0], 2)                                 # 3 个联网步骤串行，只有不联网的那个能同时跑

    def test_bad_graph(self):
        with self.assertRaises(ValueError):
            run(R.run([StepSpec("a", lambda c, r: 1, 5, depends_on=("b",)), StepSpec("b", lambda c, r: 1, 5, depends_on=("a",))], ctx()))
        with self.assertRaises(ValueError):
            run(R.run([StepSpec("a", lambda c, r: 1, 5, depends_on=("nope",))], ctx()))


# ================================================================ 调度表

class ScheduleTest(unittest.TestCase):
    def test_weekday_numbers_are_crontab_style(self):
        pm, sel, intra = S.JOBS["premarket"], S.JOBS["stock_selection"], S.JOBS["intraday"]
        self.assertEqual(S.next_fire(pm, t("2026-11-27T07:00")), t("2026-11-30T06:30"))     # 周五之后是周一，不是周六
        self.assertEqual(S.last_fire(pm, t("2026-11-30T07:00"), dt.timedelta(hours=24)), t("2026-11-30T06:30"))
        self.assertEqual(S.next_fire(sel, t("2026-11-30T00:00")), t("2026-12-05T10:00"))    # 周六
        self.assertEqual(len(S.expected_fires(intra, t("2026-11-27T00:00"), t("2026-11-27T23:59"))), 10)   # 每 30 分钟
        self.assertEqual(S.expected_fires(intra, t("2026-11-28T00:00"), t("2026-11-29T23:59")), [])   # 周末没有
        self.assertEqual(S.last_fire(intra, t("2026-11-27T10:17"), dt.timedelta(hours=1)), t("2026-11-27T10:00"))

    def test_run_id(self):
        self.assertEqual(S.run_id_for("intraday", t("2026-11-27T10:15")), "fw-intraday-202611271015")
        self.assertEqual(S.run_id_for("premarket", t("2026-11-27T10:15"), 7), "fw-premarket-202611271015-m7")


# ================================================================ 命令队列

class ControlTest(TempEnv):
    def test_enqueue_take_finish_and_pause(self):
        with self.assertRaises(ValueError):
            control.enqueue("nope")
        cid = control.enqueue("intraday", "run", {"slot": "10:15"})
        self.assertEqual(control.get(cid)["status"], "pending")
        got = control.take_pending()
        self.assertEqual([(c["id"], c["payload"]) for c in got], [(cid, {"slot": "10:15"})])
        self.assertEqual(control.take_pending(), [])
        control.finish(cid, "done", {"ok": 1})
        self.assertEqual(control.get(cid)["result"], {"ok": 1})
        control.enqueue("weekly", "pause")
        self.assertEqual(control.paused_jobs(), {"weekly"})
        control.enqueue("weekly", "resume")
        self.assertEqual(control.paused_jobs(), set())

    def test_recover(self):
        from fw.store import db, records
        with db.session() as conn:
            records.run_start(conn, "r-old", "intraday", "2026-11-27")
            conn.execute("INSERT INTO job_steps(run_id, step, attempt, status, started_at) VALUES ('r-old','s',1,'running',?)", (C.iso(),))
            conn.execute("INSERT INTO job_commands(job, action, payload, status, created_at) VALUES ('close','run','{}','pending','2020-01-01T00:00:00+08:00')")
        fresh = control.enqueue("close")
        rec = control.recover()
        self.assertEqual([r["run_id"] for r in rec["crashed_runs"]], ["r-old"])
        self.assertEqual((rec["crashed_steps"], rec["expired_commands"]), (1, 1))
        self.assertEqual(control.get(fresh)["status"], "pending")                         # 刚提交的不作废
        with db.session() as conn:
            self.assertEqual(db.one(conn, "SELECT status FROM job_runs WHERE run_id='r-old'")["status"], "crashed")

    def test_heartbeat(self):
        self.assertFalse(control.daemon_alive()[0])
        control.heartbeat({"pid": 1})
        self.assertTrue(control.daemon_alive()[0])
        control.heartbeat({"stopped": True})
        self.assertFalse(control.daemon_alive()[0])


# ================================================================ daemon

CALLS = []
GATE = {}


async def fake_job(c):
    CALLS.append((c.job, c.trigger, c.run_id, c.trade_date, c.force, c.decide_llm))
    ev = GATE.get(c.job)
    if ev:
        await ev.wait()
    if c.params.get("fail"):
        raise RuntimeError("业务失败")
    return {"ok": True, "trade_date": c.trade_date}


def fake_jobs():
    mod = __name__
    return {"fa": S.JobSpec("fa", ("0 10 * * 1-5",), "a", 60, 300, f"{mod}:fake_job"),
            "fb": S.JobSpec("fb", ("15 10 * * 1-5",), "b", 60, 300, f"{mod}:fake_job")}


class DaemonTest(TempEnv):
    def setUp(self):
        super().setUp()
        CALLS.clear()
        GATE.clear()
        self.ps = [mock.patch.dict(S.JOBS, fake_jobs(), clear=True), mock.patch("fw.agent.output.alert")]
        self.alert = None
        for p in self.ps:
            r = p.start()
            if not isinstance(r, dict):
                self.alert = r

    def tearDown(self):
        for p in reversed(self.ps):
            p.stop()
        super().tearDown()

    def make(self):
        from fw.daemon import Daemon
        return Daemon(threads=2, poll_s=0.05, lookback_h=24)

    def test_commands_run_reject_and_finish(self):
        async def go():
            d = self.make()
            GATE["fa"] = asyncio.Event()
            c1 = control.enqueue("fa", "run", {"trade_date": "2026-11-27", "force": True, "decide_llm": False})
            c2 = control.enqueue("fa", "run", {})
            c3 = control.enqueue("fb", "pause")
            await d.handle_commands()
            self.assertEqual(control.get(c2)["status"], "failed")
            self.assertIn("同名作业同时只跑一个", control.get(c2)["error"])
            self.assertEqual(control.get(c3)["status"], "done")
            GATE["fa"].set()
            await asyncio.sleep(0.05)
            for _ in range(40):
                if control.get(c1)["status"] == "done":
                    break
                await asyncio.sleep(0.05)
            r = control.get(c1)
            self.assertEqual(r["status"], "done")
            self.assertTrue(r["result"]["run_id"].endswith(f"-m{c1}"))
            self.assertEqual(CALLS[0][1:2] + CALLS[0][3:], ("manual", "2026-11-27", True, False))
            self.assertIsNone(d.busy("fa"))
        run(go())

    def test_failure_marks_and_alerts_once(self):
        async def go():
            d = self.make()
            cid = control.enqueue("fa", "run", {"fail": True})
            await d.handle_commands()
            await asyncio.gather(*[t for t, _ in d.running.values()], return_exceptions=True)
            await asyncio.sleep(0.05)
            return cid
        cid = run(go())
        r = control.get(cid)
        self.assertEqual(r["status"], "failed")
        self.assertIn("业务失败", r["error"])
        from fw.store import db
        with db.session() as conn:
            row = db.one(conn, "SELECT status, trigger FROM job_runs WHERE run_id=?", (r["result"]["run_id"],))
        self.assertEqual((row["status"], row["trigger"]), ("failed", "manual"))
        self.alert.assert_called_once()
        self.assertEqual(self.alert.call_args.kwargs["dedup_key"], f"flowfail-{r['result']['run_id']}")

    def test_catchup_missing_and_crashed_only(self):
        from fw.store import db, records
        now = t("2026-11-27T10:20")
        with db.session() as conn:            # fa 10:00 已完成；fb 10:15 上次崩溃
            records.run_start(conn, "fw-fa-202611271000", "fa", "2026-11-27")
            records.run_end(conn, "fw-fa-202611271000", "completed")
            records.run_start(conn, "fw-fb-202611271015", "fb", "2026-11-27")

        async def go():
            d = self.make()
            with mock.patch.object(C, "now", return_value=now):
                await asyncio.to_thread(control.recover)
                out = await d.catchup()
            await asyncio.gather(*[t for t, _ in d.running.values()], return_exceptions=True)
            return out
        out = run(go())
        self.assertEqual([(x["job"], x["run_id"], x["why"]) for x in out], [("fb", "fw-fb-202611271015", "上次运行中断")])
        self.assertEqual([(c[0], c[1], c[2]) for c in CALLS], [("fb", "catchup", "fw-fb-202611271015")])

    def test_start_stop_with_pause_and_status(self):
        control.enqueue("fb", "pause")

        async def go():
            d = self.make()
            await d.start(catchup=False, monitor=False)
            try:
                st = {j["job"]: j for j in d.status()["jobs"]}
                self.assertTrue(st["fb"]["paused"])
                self.assertIsNone(st["fb"]["next_run"])
                self.assertFalse(st["fa"]["paused"])
                self.assertIsNotNone(st["fa"]["next_run"])
                cid = control.enqueue("fb", "resume")
                d.wake()
                for _ in range(40):
                    if control.get(cid)["status"] == "done":
                        break
                    await asyncio.sleep(0.05)
                self.assertFalse({j["job"]: j for j in d.status()["jobs"]}["fb"]["paused"])
                self.assertTrue(control.daemon_alive()[0])
            finally:
                await d.stop()
            self.assertFalse(control.daemon_alive()[0])
        run(go())

    def test_cron_fire_uses_planned_time_and_drops_when_busy(self):
        async def go():
            d = self.make()
            GATE["fa"] = asyncio.Event()
            with mock.patch.object(C, "now", return_value=t("2026-11-27T10:03")):
                first = asyncio.ensure_future(d._fire("fa"))
                await asyncio.sleep(0.05)
                await d._fire("fa")                                     # 上一个还在跑：丢弃
            GATE["fa"].set()
            await first
        run(go())
        self.assertEqual([(c[1], c[2]) for c in CALLS], [("cron", "fw-fa-202611271000")])   # 迟到 3 分钟仍按 10:00 计划时间


# ================================================================ 流程

class PremarketResumeTest(TempEnv):
    def test_resume_only_decides(self):
        from fw.flows import common as G
        from fw.flows import flows as F
        from fw.store import db, records
        c = RunContext(job="premarket", run_id="fw-premarket-202611270630", scheduled_at=t("2026-11-27T06:30"),
                       trade_date="2026-11-27", trigger="catchup")
        g = G.Guard("premarket", "2026-11-27", None, c.scheduled_at, False, False, None, c.run_id, trigger="catchup")
        with db.session() as conn:
            records.run_start(conn, c.run_id, "premarket", "2026-11-27")
            records.run_phase(conn, c.run_id, "decide")
            conn.execute("UPDATE job_runs SET status='crashed' WHERE run_id=?", (c.run_id,))
        prepare = mock.Mock(side_effect=AssertionError("不应重跑准备阶段"))
        decided = []
        with mock.patch.object(F, "deadline_guard", return_value=g), \
             mock.patch.object(F, "PREMARKET_PREPARE", [StepSpec("x", prepare, 5)]), \
             mock.patch.object(F, "decide", lambda task, slot=True: lambda cx, r: decided.append((task, cx.run_id)) or {"ok": 1}):
            out = run(F.run_premarket(c))
        self.assertIn("resumed", out)
        self.assertEqual(decided, [("premarket", c.run_id)])
        prepare.assert_not_called()
        with db.session() as conn:
            row = db.one(conn, "SELECT status, phase FROM job_runs WHERE run_id=?", (c.run_id,))
        self.assertEqual((row["status"], row["phase"]), ("completed", "decide"))

    def test_full_run_marks_phase_and_gate_failure_blocks_decide(self):
        from fw.flows import common as G
        from fw.flows import flows as F
        from fw.store import db
        c = RunContext(job="premarket", run_id="fw-premarket-202611270630", scheduled_at=t("2026-11-27T06:30"),
                       trade_date="2026-11-27")
        g = G.Guard("premarket", "2026-11-27", None, c.scheduled_at, False, False, None, c.run_id)

        def gate_fail(cx, r):
            raise RuntimeError("关键数据缺失")
        decided = []
        prep = [StepSpec("data_gate", gate_fail, 5), StepSpec("research_digest", lambda cx, r: {"ok": True}, 5),
                StepSpec("build_context", lambda cx, r: {"ctx": 1}, 5, depends_on=("data_gate",))]
        with mock.patch.object(F, "deadline_guard", return_value=g), mock.patch.object(F, "PREMARKET_PREPARE", prep), \
             mock.patch.object(F, "decide", lambda task, slot=True: lambda cx, r: decided.append(task)):
            with self.assertRaises(R.StepFailed):
                run(F.run_premarket(c))
        self.assertEqual(decided, [])                                   # 数据门失败：不决策、不发建议
        with db.session() as conn:
            self.assertEqual(db.one(conn, "SELECT phase FROM job_runs WHERE run_id=?", (c.run_id,))["phase"], "prepare")


class DecideFallbackTest(unittest.TestCase):
    def test_second_attempt_uses_fallback(self):
        from fw.agent import tasks
        from fw.flows import flows as F
        from fw.llm import config as LC
        with mock.patch.object(tasks, "decide", return_value={"ok": 1}) as dec, \
             mock.patch.object(LC, "ready", return_value=(True, "")):
            fn = F.decide("intraday")
            fn(ctx(slot="10:15"), {})
            fn(ctx(slot="10:15", attempt=2), {})
        self.assertEqual([k.kwargs["model_ref"] for k in dec.call_args_list], [None, "fallback"])
        self.assertEqual(dec.call_args_list[0].args, ("2026-11-27", "intraday", "10:15"))


if __name__ == "__main__":
    unittest.main()
