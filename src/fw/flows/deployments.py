"""注册所有定时部署（改调度只改这个文件，再运行 `fw flows deploy`）。

时区 Asia/Shanghai；work pool fw-local（process 类型）；每个 deployment 同时只允许一个运行，
新的到点时上一个还没结束 → 取消新的（CANCEL_NEW）。截止时间与补跑策略见 fw.flows.common.deadline_guard。
"""
from __future__ import annotations

import os

import fw  # noqa: F401
from fw import common as C

TZ = "Asia/Shanghai"
POOL = os.environ.get("FW_WORK_POOL", "fw-local")
ENTRY = "src/fw/flows/flows.py"
ENTRY_SELECTION = "src/fw/flows/selection.py"

INTRADAY_CRONS = ["30,45 9 * * 1-5", "0,15,30,45 10 * * 1-5", "0,15,30 11 * * 1-5", "0,15,30,45 13,14 * * 1-5",
                  "0 15 * * 1-5"]

DEPLOYMENTS = [
    # (flow 函数名, deployment 名, cron 列表, 说明, 入口文件)
    ("premarket", "premarket", ["30 6 * * 1-5"], "盘前全流程：采集 → 计算（含执行计划 / 两仓额度）→ 数据门 → 上下文 → 08:45 逐股 verdict + 全局决策 → 通知", ENTRY),
    ("premarket_watchdog", "premarket_watchdog", ["40 8 * * 1-5"], "开盘前兜底：今天没有盘前运行记录就补触发", ENTRY),
    ("intraday", "intraday", INTRADAY_CRONS, "盘中 17 个时点：快照 → 触发器（信号属性）→ 每个时点逐股 verdict + 全局决策", ENTRY),
    ("close", "close", ["5 15 * * 1-5"], "收盘：快照 → 评估 →（live）旧评估/校准 → 复盘", ENTRY),
    ("weekly", "weekly", ["0 17 * * 1-5"], "每天触发，守卫只放行本周最后一个交易日", ENTRY),
    ("stock_selection", "stock_selection", ["0 10 * * 6"], "周六 10:00 周度选股：全市场候选 → 信号卡 → LLM 初筛 / 下钻 / 逐只结论 / 定稿 → 观察池 20 只 + 执行计划", ENTRY_SELECTION),
    ("maintenance", "maintenance", ["0 20 * * *"], "备份、清理、schema 自检、Prefect 运行记录清理", ENTRY),
]


def deploy_all(paused: bool = False) -> list[str]:
    from prefect import flow as _flow
    from prefect.client.schemas.objects import ConcurrencyLimitConfig, ConcurrencyLimitStrategy
    from prefect.schedules import Cron
    out = []
    for fn, name, crons, desc, entry in DEPLOYMENTS:
        f = _flow.from_source(source=C.ROOT, entrypoint=f"{entry}:{fn}")
        dep_id = f.deploy(
            name=name, work_pool_name=POOL, build=False, push=False, paused=paused,
            schedules=[Cron(c, timezone=TZ) for c in crons],
            concurrency_limit=ConcurrencyLimitConfig(limit=1, collision_strategy=ConcurrencyLimitStrategy.CANCEL_NEW),
            description=desc, tags=["fate-wheel", "shadow" if C.is_shadow() else "live"],
            job_variables={"working_dir": C.ROOT}, print_next_steps=False)
        out.append(f"{fn}/{name} → {dep_id}")
    return out


if __name__ == "__main__":
    import sys
    for line in deploy_all(paused="--paused" in sys.argv):
        print(line)
