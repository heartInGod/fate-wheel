"""fw-daemon：单进程后台（docs/refactor/single_process_daemon_design.md）。

一个 Python 进程、一个 asyncio 事件循环，同时承载：
  - APScheduler AsyncIOScheduler：按 fw.flows.schedule.JOBS 定时触发（Asia/Shanghai）
  - 命令队列消费：每秒读 fw.db.job_commands（fw ctl run/pause/resume、控制台触发、盘前兜底）
  - 启动补偿：上次进程留下的 running 标为 crashed；每个作业最近一个计划触发点若没有运行记录（或已崩溃）就补跑一次
  - 控制台 HTTP 服务（FastAPI + uvicorn，127.0.0.1:8765，fw.webapp）
  - 实时盯盘（fw.monitor）：盘中每分钟采样持仓 + 自选的行情与主力资金，规则成立后插入一次盘中分析（trigger=signal）
  - 作业执行：流程编排在事件循环里，同步业务函数在本进程线程池（daemon.threads，默认 6）里执行

用法：fw daemon [--port N] [--no-catchup]   （平时由 systemd 服务 fw-daemon 运行；fw web 是同一个入口）
同名作业同一时间只跑一个：定时触发撞上正在运行的同名作业时丢弃新触发，手动触发直接拒绝并在 job_commands 写明原因。
"""
from __future__ import annotations

import asyncio
import datetime as dt
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor

from fw import common as C
from fw import control
from fw.flows import schedule as S
from fw.flows.common import sched_log
from fw.flows.runner import RunContext


def _log():
    from fw.util import logroll
    return logroll.logger("daemon")


def _brief(obj, limit=1500):
    """命令结果只留摘要（标量字段 + 顶层键名），不把整份上下文塞进 job_commands。"""
    if isinstance(obj, dict):
        keep = {k: v for k, v in obj.items() if v is None or isinstance(v, (str, int, float, bool))}
        keep["keys"] = sorted(obj)
        return keep
    return {"result": str(obj)[:limit]}


class Daemon:
    def __init__(self, threads: int | None = None, poll_s: float | None = None, lookback_h: float | None = None):
        cfg = C.system_config().get("daemon") or {}
        self.threads = int(threads or cfg.get("threads", 6))
        self.poll_s = float(poll_s or cfg.get("poll_seconds", 1.0))
        self.lookback = dt.timedelta(hours=float(lookback_h or cfg.get("lookback_hours", 24)))
        self.scheduler = None
        self.pool: ThreadPoolExecutor | None = None
        self.running: dict[str, tuple[asyncio.Task, RunContext]] = {}
        self.started_at: str | None = None
        self.recovered: dict = {}
        self.catchups: list[dict] = []
        self._bg: list[asyncio.Task] = []
        self._wake = asyncio.Event()
        self.loop: asyncio.AbstractEventLoop | None = None
        self.monitor = None                     # fw.monitor.Monitor（盯盘循环启动后才有）
        self._market_task: asyncio.Task | None = None

    # ------------------------------------------------------------ 上下文

    def make_ctx(self, job: str, trigger: str, scheduled_at: dt.datetime, payload: dict | None = None,
                 seq: int | None = None) -> RunContext:
        p = dict(payload or {})
        params = {k: v for k, v in p.items() if k not in ("trade_date", "slot", "force", "decide_llm", "trigger")}
        return RunContext(job=job, run_id=S.run_id_for(job, scheduled_at, seq), scheduled_at=scheduled_at,
                          trade_date=C.norm_date(p["trade_date"]) if p.get("trade_date") else None, slot=p.get("slot"),
                          force=bool(p.get("force")), decide_llm=p.get("decide_llm", True) is not False,
                          trigger=trigger, params=params)

    def busy(self, job: str) -> RunContext | None:
        t = self.running.get(job)
        return t[1] if t and not t[0].done() else None

    # ------------------------------------------------------------ 执行

    async def _execute(self, ctx: RunContext) -> dict:
        """调用前必须已登记到 self.running（检查与登记之间没有 await，单线程事件循环里是原子的）。"""
        t0 = time.time()
        sched_log(f"{ctx.job} 开始（{ctx.trigger}，{ctx.run_id}）")
        try:
            out = await S.execute(ctx)
            sched_log(f"{ctx.job} 结束 {time.time() - t0:.0f}s（{ctx.run_id}）")
            return out
        except asyncio.CancelledError:
            sched_log(f"{ctx.job} 被中断（后台停止，{ctx.run_id}）")
            raise
        except Exception as e:  # noqa: BLE001  失败已在 execute 里记账告警；这里只记日志，不让异常带倒调度器
            _log().error("%s 失败（%s）：%s: %s", ctx.job, ctx.run_id, type(e).__name__, e)
            raise
        finally:
            cur = self.running.get(ctx.job)
            if cur and cur[0] is asyncio.current_task():
                self.running.pop(ctx.job, None)

    def launch(self, ctx: RunContext, cmd_id: int | None = None) -> asyncio.Task | None:
        """后台启动一次运行；同名作业正在跑时返回 None。"""
        if self.busy(ctx.job):
            return None
        ctx = self._attach_monitor(ctx)

        async def go():
            try:
                res = await self._execute(ctx)
            except asyncio.CancelledError:
                if cmd_id:
                    await asyncio.to_thread(control.finish, cmd_id, "failed", None, "后台停止，运行中断")
                raise
            except Exception as e:  # noqa: BLE001
                if cmd_id:
                    await asyncio.to_thread(control.finish, cmd_id, "failed", {"run_id": ctx.run_id}, f"{type(e).__name__}: {e}")
                return None
            if cmd_id:
                await asyncio.to_thread(control.finish, cmd_id, "done", {"run_id": ctx.run_id, **_brief(res)})
            return res
        task = asyncio.ensure_future(go())
        self.running[ctx.job] = (task, ctx)
        return task

    async def _fire(self, job: str):
        """APScheduler 定时触发。计划时间取「最后一个不晚于现在的触发点」，迟到运行也按原时点判断是否过期。"""
        spec = S.JOBS[job]
        now = C.now()
        sched_at = S.last_fire(spec, now + dt.timedelta(seconds=2), dt.timedelta(seconds=spec.grace_s + 120)) or now
        ctx = self.make_ctx(job, "cron", sched_at)
        other = self.busy(job)
        if other:
            if job == "intraday" and other.trigger == "signal":
                sched_log(f"intraday {sched_at:%H:%M} 到点时信号触发的分析（{other.run_id}）还在运行，本时点已由它覆盖")
            else:
                sched_log(f"{job} {sched_at:%H:%M} 到点时上一个运行（{other.run_id}）还没结束，丢弃本次触发")
            return
        ctx = self._attach_monitor(ctx)
        self.running[job] = (asyncio.current_task(), ctx)
        try:
            await self._execute(ctx)
        except Exception:  # noqa: BLE001
            pass

    def _on_event(self, ev):
        from apscheduler.events import EVENT_JOB_MAX_INSTANCES, EVENT_JOB_MISSED
        when = getattr(ev, "scheduled_run_time", None)
        if ev.code == EVENT_JOB_MISSED:
            sched_log(f"{ev.job_id} 错过 {when:%m-%d %H:%M}（超出迟到宽限，未补跑）")
        elif ev.code == EVENT_JOB_MAX_INSTANCES:
            sched_log(f"{ev.job_id} {when:%H:%M} 上一个运行还没结束，丢弃本次触发")
        else:
            _log().error("调度器异常 %s：%s", ev.job_id, getattr(ev, "exception", ""))

    # ------------------------------------------------------------ 命令队列

    async def handle_commands(self) -> int:
        cmds = await asyncio.to_thread(control.take_pending)
        for c in cmds:
            job, act, cid = c["job"], c["action"], c["id"]
            try:
                if job not in S.JOBS:
                    raise ValueError(f"没有这个作业：{job}")
                if act in ("pause", "resume"):
                    if self.scheduler:
                        (self.scheduler.pause_job if act == "pause" else self.scheduler.resume_job)(job)
                    sched_log(f"{job} 已{'暂停' if act == 'pause' else '恢复'}定时（命令 {cid}）")
                    await asyncio.to_thread(control.finish, cid, "done", {"job": job, "paused": act == "pause"})
                elif act == "run":
                    other = self.busy(job)
                    if other:
                        await asyncio.to_thread(control.finish, cid, "failed", None,
                                                f"{job} 正在运行（{other.run_id}），同名作业同时只跑一个；结束后再提交")
                        continue
                    trig = c["payload"].get("trigger") or "manual"
                    ctx = self.make_ctx(job, trig, C.now().replace(microsecond=0), c["payload"], cid)
                    self.launch(ctx, cid)
                    sched_log(f"{job} 手动触发（命令 {cid}，{trig}，{ctx.run_id}）")
                else:
                    raise ValueError(f"不支持的命令：{act}")
            except Exception as e:  # noqa: BLE001
                await asyncio.to_thread(control.finish, cid, "failed", None, f"{type(e).__name__}: {e}")
        return len(cmds)

    async def _poll_loop(self):
        while True:
            try:
                await self.handle_commands()
            except Exception as e:  # noqa: BLE001
                _log().error("命令队列处理失败：%s", e)
            try:
                await asyncio.wait_for(self._wake.wait(), self.poll_s)
            except TimeoutError:
                pass
            self._wake.clear()

    def wake(self):
        """控制台提交命令后立即消费，不等下一个轮询周期（可从任意线程调用）。"""
        if self.loop is not None:
            self.loop.call_soon_threadsafe(self._wake.set)

    async def _heartbeat_loop(self):
        while True:
            try:
                await asyncio.to_thread(control.heartbeat, self._hb())
            except Exception as e:  # noqa: BLE001
                _log().warning("心跳写入失败：%s", e)
            await asyncio.sleep(30)

    def _hb(self, **kw) -> dict:
        return {"pid": os.getpid(), "started_at": self.started_at,
                "running": {j: c.run_id for j, (t, c) in self.running.items() if not t.done()},
                "monitor": self.monitor.status() if self.monitor else None, **kw}

    # ------------------------------------------------------------ 启动补偿

    async def catchup(self) -> list[dict]:
        """每个作业只看回看窗口内最后一个计划触发点：没有运行记录或上次崩溃 → 补跑一次（trigger=catchup，沿用确定性 run_id）。
        过期与否由守卫判断（过期会记一条 skipped）；盘前同时补跑时不再补盘前兜底，避免重复触发。"""
        from fw.store import db
        now = C.now()
        paused = await asyncio.to_thread(control.paused_jobs)
        out = []
        for spec in S.JOBS.values():
            if spec.name in paused:
                continue
            if spec.name == "premarket_watchdog" and any(x["job"] == "premarket" for x in out):
                continue
            fire = S.last_fire(spec, now, self.lookback)
            if not fire:
                continue
            rid = S.run_id_for(spec.name, fire)

            def status(rid=rid):
                with db.session() as conn:
                    r = db.one(conn, "SELECT status FROM job_runs WHERE run_id=?", (rid,))
                return r["status"] if r else None
            st = await asyncio.to_thread(status)
            if st not in (None, "crashed"):
                continue
            ctx = self.make_ctx(spec.name, "catchup", fire)
            if self.launch(ctx):
                why = "上次运行中断" if st == "crashed" else "没有运行记录"
                out.append({"job": spec.name, "scheduled_at": fire.isoformat(timespec="minutes"), "run_id": rid, "why": why})
                sched_log(f"启动补偿：{spec.name} {fire:%m-%d %H:%M}（{why}）")
        self.catchups = out
        return out

    # ------------------------------------------------------------ 实时盯盘（fw.monitor；docs/refactor/realtime_monitor_design.md）

    def _attach_monitor(self, ctx: RunContext) -> RunContext:
        """今天的盘中分析（定时 / 补偿 / 手动 / 信号）启动时带走待处理的盯盘事件，并以此刻为下一轮偏移类规则的基准。"""
        mon = self.monitor
        if ctx.job != "intraday" or mon is None or not mon.trading or mon.day != C.today_str():
            return ctx
        if ctx.trade_date and ctx.trade_date != mon.day:
            return ctx
        from fw import monitor as M
        payload, ids = mon.take_for_run(ctx.trigger, C.now())
        if ids:
            asyncio.ensure_future(asyncio.to_thread(M.link_events, ids, ctx.run_id))
        return ctx.with_(params={**ctx.params, "monitor": payload})

    async def _monitor_loop(self):
        from fw import monitor as M
        self.monitor = self.monitor or M.Monitor()
        while True:
            try:
                wait = await self.monitor_tick()
            except Exception as e:  # noqa: BLE001  盯盘出错不影响调度与作业
                _log().error("盯盘失败：%s: %s", type(e).__name__, e)
                wait = 60
            await asyncio.sleep(max(1.0, wait))

    async def monitor_tick(self, now: dt.datetime | None = None) -> float:
        """一次盯盘：时段 / 交易日判断 → 采样 → 检测 → 落盘 → 判断是否插入盘中分析。返回距下一次的秒数。"""
        from fw import monitor as M
        mon = self.monitor
        cfg = await asyncio.to_thread(M.load_cfg)
        now = now or C.now()
        if not cfg["enabled"]:
            return 60
        if not M.in_windows(now, cfg["sample_windows"]):
            nxt = M.seconds_to_window(now, cfg["sample_windows"])
            return min(nxt, 300) if nxt else 600
        d = C.today_str(now)
        if mon.day != d:
            mon.start_day(await asyncio.to_thread(M.load_day, d))
            st = mon.status()
            sched_log(f"盯盘：{d} {'开始' if mon.trading else '不盯（非交易日）'}，标的 {st['codes']} 只"
                      + (f"，恢复待处理事件 {st['pending']} 条" if st["pending"] else ""))
        if not mon.trading:
            return 600
        if mon.universe_at is None or (now - mon.universe_at).total_seconds() >= 600:
            mon.refresh_universe(await asyncio.to_thread(M.universe, d))
        if (self._market_task is None or self._market_task.done()) and (
                mon.last_market_at is None or (now - mon.last_market_at).total_seconds() >= cfg["market_interval_s"] - 5):
            self._market_task = asyncio.ensure_future(self._monitor_market(cfg, d))
        s = await asyncio.to_thread(M.sample, list(mon.det.secs), cfg["indices"], now, mon.flow_pref)
        if mon.day != d:
            return 1
        events = mon.feed(s, cfg)
        await asyncio.to_thread(M.save, d, s, events)
        self._log_events(events)
        self.maybe_signal(cfg)
        return max(1.0, cfg["interval_s"] - (C.now() - now).total_seconds())

    async def _monitor_market(self, cfg: dict, d: str):
        from fw import monitor as M
        try:
            s = await asyncio.to_thread(M.sample_market)
            if self.monitor.day != d:
                return
            events = self.monitor.feed(s, cfg)
            await asyncio.to_thread(M.save, d, s, events)
            self._log_events(events)
            self.maybe_signal(cfg)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            _log().warning("盯盘大盘采样失败：%s: %s", type(e).__name__, e)

    @staticmethod
    def _log_events(events):
        for e in events:
            sched_log(f"盯盘事件 {e['name']} {e['label']}（{'偏多' if e['side'] == 'buy' else '偏空'}"
                      f"{'' if e['trigger'] else '，只记录'}）：{e['msg']}")

    def maybe_signal(self, cfg: dict) -> asyncio.Task | None:
        """有可触发的盯盘事件且策略允许 → 插入一次盘中分析（trigger=signal）。"""
        from fw import monitor as M
        mon = self.monitor
        now = C.now()
        j = self.scheduler.get_job("intraday") if self.scheduler else None
        ok, why = M.should_fire(now, cfg, mon.pending, last_analysis_at=mon.last_analysis_at,
                                next_fixed=S.next_fire(S.JOBS["intraday"], now), signal_runs=mon.signal_runs,
                                busy=bool(self.busy("intraday")), paused=bool(j) and j.next_run_time is None)
        if not ok:
            if why != mon.last_decision and any(e.get("trigger") for e in mon.pending):
                sched_log(f"盯盘：暂不拉起分析（{why}）")
            mon.last_decision = why
            return None
        mon.last_decision = None
        ctx = self.make_ctx("intraday", "signal", now.replace(second=0, microsecond=0))
        ctx = ctx.with_(run_id=ctx.run_id + "-sig")
        task = self.launch(ctx)
        if task:
            sched_log(f"盯盘触发盘中分析（{ctx.run_id}）：{why}")
        return task

    # ------------------------------------------------------------ 启停

    async def start(self, catchup: bool = True, monitor: bool = True):
        from apscheduler.events import EVENT_JOB_ERROR, EVENT_JOB_MAX_INSTANCES, EVENT_JOB_MISSED
        from apscheduler.schedulers.asyncio import AsyncIOScheduler
        loop = asyncio.get_running_loop()
        self.loop = loop
        self.pool = ThreadPoolExecutor(self.threads, thread_name_prefix="fw-job")
        loop.set_default_executor(self.pool)
        self.started_at = C.iso()
        self.recovered = await asyncio.to_thread(control.recover)
        if self.recovered["crashed_runs"] or self.recovered["interrupted_commands"] or self.recovered["expired_commands"]:
            sched_log(f"启动恢复：{self.recovered}")
        self.scheduler = AsyncIOScheduler(timezone=S.TZ_NAME, event_loop=loop)
        for spec in S.JOBS.values():
            self.scheduler.add_job(self._fire, S.trigger(spec), args=[spec.name], id=spec.name, name=spec.name,
                                   coalesce=True, max_instances=1, misfire_grace_time=spec.grace_s, replace_existing=True)
        self.scheduler.add_listener(self._on_event, EVENT_JOB_MISSED | EVENT_JOB_MAX_INSTANCES | EVENT_JOB_ERROR)
        self.scheduler.start()
        for job in await asyncio.to_thread(control.paused_jobs):
            if job in S.JOBS:
                self.scheduler.pause_job(job)
        if catchup:
            await self.catchup()
        self._bg = [asyncio.ensure_future(self._poll_loop()), asyncio.ensure_future(self._heartbeat_loop())]
        if monitor:
            self._bg.append(asyncio.ensure_future(self._monitor_loop()))
        _log().info("fw-daemon 已启动：pid %s，线程池 %s，作业 %s 个", os.getpid(), self.threads, len(S.JOBS))

    async def stop(self, grace_s: float = 10):
        for t in self._bg:
            t.cancel()
        if self._market_task and not self._market_task.done():
            self._market_task.cancel()
        if self.scheduler and self.scheduler.running:
            self.scheduler.shutdown(wait=False)
        tasks = [t for t, _ in self.running.values() if not t.done()]
        for t in tasks:
            t.cancel()
        if tasks:
            await asyncio.wait(tasks, timeout=grace_s)
        await asyncio.gather(*self._bg, return_exceptions=True)
        try:
            await asyncio.to_thread(control.heartbeat, self._hb(stopped=True))
        except Exception:  # noqa: BLE001
            pass
        if self.pool:
            self.pool.shutdown(wait=False, cancel_futures=True)
        _log().info("fw-daemon 已停止（中断 %d 个运行）", len(tasks))

    # ------------------------------------------------------------ 状态（控制台）

    def status(self) -> dict:
        jobs = []
        for spec in S.JOBS.values():
            j = self.scheduler.get_job(spec.name) if self.scheduler else None
            run = self.busy(spec.name)
            jobs.append({"job": spec.name, "desc": spec.desc, "crons": list(spec.crons),
                         "paused": bool(j) and j.next_run_time is None,
                         "next_run": j.next_run_time.astimezone(C.TZ).isoformat(timespec="minutes") if j and j.next_run_time else None,
                         "running": run.run_id if run else None})
        busy_threads = len(getattr(self.pool, "_threads", ())) if self.pool else 0
        return {"pid": os.getpid(), "started_at": self.started_at, "threads": self.threads, "threads_started": busy_threads,
                "scheduler": bool(self.scheduler and self.scheduler.running), "jobs": jobs,
                "recovered": {k: (len(v) if isinstance(v, list) else v) for k, v in self.recovered.items()},
                "catchups": self.catchups, "monitor": self.monitor.status() if self.monitor else None}


async def serve(host: str | None = None, port: int | None = None, catchup: bool = True):
    import contextlib
    import signal
    import uvicorn
    from fw import webapp

    class Server(uvicorn.Server):
        def capture_signals(self):
            """信号由 daemon 自己处理：uvicorn 默认在退出后用系统默认处理器重新抛出 SIGTERM，进程会在 stop() 之前直接结束。"""
            return contextlib.nullcontext()

    cfg = webapp.web_cfg()
    host, port = host or cfg["host"], int(port or cfg["port"])
    d = Daemon()
    await d.start(catchup=catchup)
    server = Server(uvicorn.Config(webapp.create_app(d), host=host, port=port, log_level="warning",
                                   access_log=False, lifespan="off"))
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, lambda s=sig: (_log().info("收到 %s，准备停止", signal.Signals(s).name),
                                                     setattr(server, "should_exit", True)))
    print(f"fate-wheel 后台已启动：控制台 http://localhost:{port}/web/console.html（监听 {host}:{port}）", flush=True)
    try:
        await server.serve()
    finally:
        await d.stop()


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    port = int(argv[argv.index("--port") + 1]) if "--port" in argv else None
    from fw.util import logroll
    logroll.logger("daemon")
    asyncio.run(serve(port=port, catchup="--no-catchup" not in argv))
    return 0


if __name__ == "__main__":
    sys.exit(main())
