"""唯一调度表（改调度只改这个文件，然后重启 fw-daemon）+ 作业统一执行入口 execute()。

时区 Asia/Shanghai。同名作业同一时间只跑一个（daemon 运行表 + APScheduler max_instances=1，迟到的新触发被丢弃）；
grace_s 是 APScheduler 的迟到宽限（misfire_grace_time，按 config/guards.json 的截止时间推导）：进程在运行但事件循环
被卡住 / 机器睡眠后恢复时，宽限内补跑一次（coalesce 合并多次错过）。进程不在运行期间错过的触发点由 daemon 启动补偿处理。
是否真正执行仍由每个流程第一步的守卫决定（日历 / 截止时间 / 去重 / 前置条件）。
"""
from __future__ import annotations

import asyncio
import datetime as dt
import importlib
from dataclasses import dataclass

TZ_NAME = "Asia/Shanghai"

INTRADAY_CRONS = ("30,45 9 * * 1-5", "0,15,30,45 10 * * 1-5", "0,15,30 11 * * 1-5", "0,15,30,45 13,14 * * 1-5",
                  "0 15 * * 1-5")


@dataclass(frozen=True)
class JobSpec:
    name: str
    crons: tuple
    desc: str
    timeout_s: int        # 整个作业的超时（旧 flow timeout_seconds）
    grace_s: int          # misfire_grace_time（秒）
    entry: str            # "模块:async 函数"，延迟导入

    def call(self):
        mod, fn = self.entry.split(":")
        return getattr(importlib.import_module(mod), fn)


JOBS = {j.name: j for j in [
    JobSpec("premarket", ("30 6 * * 1-5",),
            "盘前全流程：采集 → 计算（含执行计划 / 两仓额度）→ 数据门 → 上下文 → 08:45 逐股 verdict + 全局决策 → 通知",
            3 * 3600, 12600, "fw.flows.flows:run_premarket"),
    JobSpec("premarket_watchdog", ("40 8 * * 1-5",), "开盘前兜底：今天没有盘前运行记录就补触发",
            300, 2400, "fw.flows.flows:run_watchdog"),
    JobSpec("intraday", INTRADAY_CRONS, "盘中 17 个时点：快照 → 触发器（信号属性）→ 每个时点逐股 verdict + 全局决策",
            840, 300, "fw.flows.flows:run_intraday"),
    JobSpec("close", ("5 15 * * 1-5",), "收盘：快照 → 评估 →（live）旧评估/校准 → 复盘",
            3 * 3600, 15 * 3600, "fw.flows.flows:run_close"),
    JobSpec("weekly", ("0 17 * * 1-5",), "每天触发，守卫只放行本周最后一个交易日",
            3 * 3600, 13 * 3600, "fw.flows.flows:run_weekly"),
    JobSpec("stock_selection", ("0 10 * * 6",),
            "周六 10:00 周度选股：全市场候选 → 信号卡 → LLM 初筛 / 下钻 / 逐只结论 / 定稿 → 观察池 20 只 + 执行计划",
            10 * 3600, 14 * 3600, "fw.flows.selection:run_selection"),
    JobSpec("maintenance", ("0 20 * * *",), "备份、清理、schema 自检、运行记录清理",
            3600, 4 * 3600, "fw.flows.flows:run_maintenance"),
]}


def run_id_for(job: str, scheduled_at: dt.datetime, manual_seq: int | None = None) -> str:
    """确定性 run_id：fw-<作业>-<计划时间 YYYYmmddHHMM>；手动运行再加 -m<命令号>，与定时运行互不冲突。"""
    rid = f"fw-{job}-{scheduled_at.strftime('%Y%m%d%H%M')}"
    return rid if manual_seq is None else f"{rid}-m{manual_seq}"


_DOW = ("sun", "mon", "tue", "wed", "thu", "fri", "sat", "sun")


def _dow(field: str) -> str:
    """标准 crontab 星期（0/7=周日，1=周一）→ APScheduler 的英文缩写。
    APScheduler 3.x 的 CronTrigger.from_crontab 不做这个转换（它的数字 0=周一），直接用会把 1-5 当成周二到周六。"""
    if field == "*":
        return field
    out = []
    for part in field.split(","):
        out.append("-".join(_DOW[int(x)] if x.isdigit() else x for x in part.split("-")))
    return ",".join(out)


def cron_trigger(expr: str):
    from apscheduler.triggers.cron import CronTrigger
    minute, hour, day, month, dow = expr.split()
    return CronTrigger(minute=minute, hour=hour, day=day, month=month, day_of_week=_dow(dow), timezone=TZ_NAME)


def triggers(spec: JobSpec) -> list:
    return [cron_trigger(c) for c in spec.crons]


def trigger(spec: JobSpec):
    trs = triggers(spec)
    if len(trs) == 1:
        return trs[0]
    from apscheduler.triggers.combining import OrTrigger
    return OrTrigger(trs)


def expected_fires(spec: JobSpec, since: dt.datetime, now: dt.datetime) -> list:
    """[since, now] 内的全部计划触发点（升序、去重）。3.x 没有 get_previous_fire_time，只能用 get_next_fire_time 向前枚举。"""
    out = set()
    for trg in triggers(spec):
        prev, t = None, since
        while True:
            nxt = trg.get_next_fire_time(prev, t)
            if nxt is None or nxt > now:
                break
            out.add(nxt)
            prev, t = nxt, nxt + dt.timedelta(seconds=1)
    return sorted(out)


def last_fire(spec: JobSpec, now: dt.datetime, lookback: dt.timedelta) -> dt.datetime | None:
    """最后一个不晚于 now 的计划触发点（回看 lookback）。"""
    fires = expected_fires(spec, now - lookback, now)
    return fires[-1] if fires else None


def next_fire(spec: JobSpec, now: dt.datetime) -> dt.datetime | None:
    return trigger(spec).get_next_fire_time(None, now)


async def execute(ctx) -> dict:
    """跑一个作业：作业级超时；失败 / 超时写 job_runs 并发「【系统】」告警（同一 run_id 只告警一次）后再抛出。
    被取消（后台停止）时不记失败：job_runs 留在 running，下次启动由 control.recover() 标为 crashed 并补偿。"""
    from fw.flows.common import on_job_failure
    from fw.flows.runner import StepFailed
    spec = JOBS[ctx.job]
    try:
        async with asyncio.timeout(spec.timeout_s) as tm:
            return await spec.call()(ctx)
    except asyncio.CancelledError:
        raise
    except TimeoutError as e:
        msg = f"作业超时（{spec.timeout_s}s）" if tm.expired() else f"TimeoutError: {e}"
        await asyncio.to_thread(on_job_failure, ctx, msg)
        raise
    except StepFailed as e:
        await asyncio.to_thread(on_job_failure, ctx, f"步骤 {e.step} 失败：{e.error}")
        raise
    except Exception as e:  # noqa: BLE001
        await asyncio.to_thread(on_job_failure, ctx, f"{type(e).__name__}: {e}")
        raise
