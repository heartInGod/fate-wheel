"""编排层（单进程后台 fw-daemon 调用）：schedule.py（唯一调度表）、runner.py（步骤依赖 / 重试 / 超时 / 并发闸）、
flows.py（五个流程 + 开盘前补触发）、selection.py（周六选股）、common.py（守卫、job_runs 镜像、失败告警）。"""
