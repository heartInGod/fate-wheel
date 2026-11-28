#!/bin/bash
# Prefect 实跑验证（隔离环境：PREFECT_HOME=~/.fate-wheel/prefect-test，数据写 cache/fw_test/）
ROOT=/home/fox/projects/fate-wheel
cd "$ROOT"
export PATH="$HOME/.local/bin:$HOME/.minimax-code/bin:$PATH"
export PREFECT_HOME=$HOME/.fate-wheel/prefect-test
export PREFECT_API_URL=http://127.0.0.1:4200/api
export FW_SYSTEM_CONFIG=$ROOT/cache/fw_test/system.json
export TZ=Asia/Shanghai
PY=.venv/bin/python
PF=.venv/bin/prefect
LOG=cache/fw_test/prefect_run.log
mkdir -p "$PREFECT_HOME"
: > $LOG
say(){ echo "[$(date +%H:%M:%S)] $*" | tee -a $LOG; }

say "== server"
if ! curl -sf http://127.0.0.1:4200/api/health >/dev/null; then
  nohup $PF server start --host 127.0.0.1 --port 4200 > cache/fw_test/server.log 2>&1 &
  for i in $(seq 1 60); do curl -sf http://127.0.0.1:4200/api/health >/dev/null && break; sleep 2; done
fi
curl -sf http://127.0.0.1:4200/api/health >> $LOG && say "server ok"
$PF work-pool inspect fw-local >/dev/null 2>&1 || $PF work-pool create fw-local --type process >> $LOG 2>&1
$PF gcl inspect net >/dev/null 2>&1 || $PF gcl create net --limit 1 >> $LOG 2>&1

say "== deploy（暂停定时，避免周六 20:00 前触发真实时点）"
$PY main.py flows deploy --paused >> $LOG 2>&1; say "deploy rc=$?"

say "== worker 启动"
nohup $PF worker start --pool fw-local --type process > cache/fw_test/worker.log 2>&1 &
WPID=$!
sleep 15

say "== 1. premarket（11-27 回放，force，不调 LLM）"
$PY - >> $LOG 2>&1 <<'EOF'
import asyncio, time
from prefect.deployments import run_deployment
fr = run_deployment("premarket/premarket", parameters={"trade_date": "2026-11-27", "force": True, "decide_llm": False}, timeout=1500, poll_interval=10)
print("premarket state:", fr.state.type, fr.state.message)
from prefect.client.orchestration import get_client
from prefect.client.schemas.filters import FlowRunFilter, FlowRunFilterId
async def tasks():
    async with get_client() as c:
        trs = await c.read_task_runs(flow_run_filter=FlowRunFilter(id=FlowRunFilterId(any_=[fr.id])))
        for t in sorted(trs, key=lambda t: t.start_time or t.expected_start_time):
            dur = (t.end_time - t.start_time).total_seconds() if t.end_time and t.start_time else None
            print(f"  task {t.name:28s} {t.state_type} runs={t.run_count} {dur and round(dur,1)}s")
asyncio.run(tasks())
EOF

say "== 2. intraday（11-27 14:45 回放，force，不调 LLM）"
$PY - >> $LOG 2>&1 <<'EOF'
from prefect.deployments import run_deployment
fr = run_deployment("intraday/intraday", parameters={"trade_date": "2026-11-27", "slot": "14:45", "force": True, "decide_llm": False}, timeout=600, poll_interval=5)
print("intraday state:", fr.state.type, fr.state.message)
EOF

say "== 3. 非强制运行周六日期：应被守卫跳过"
$PY - >> $LOG 2>&1 <<'EOF'
from prefect.deployments import run_deployment
fr = run_deployment("premarket/premarket", parameters={"trade_date": "2026-11-28"}, timeout=120, poll_interval=3)
print("guard state:", fr.state.type, fr.state.message)
from fw.store import db, records
with db.session() as conn:
    print("job_runs 11-28:", [(r['flow'], r['status'], r['summary']) for r in records.runs_on(conn, "2026-11-28")])
EOF

say "== 4. worker 掉线补跑行为（tick 每分钟一次）"
$PY - >> $LOG 2>&1 <<'EOF'
from prefect import flow
from prefect.schedules import Cron
f = flow.from_source(source="/home/fox/projects/fate-wheel/cache/prefect_poc", entrypoint="worker_poc.py:tick")
print("tick:", f.deploy(name="tick", work_pool_name="fw-local", build=False, push=False, schedules=[Cron("* * * * *", timezone="Asia/Shanghai")], print_next_steps=False))
f2 = flow.from_source(source="/home/fox/projects/fate-wheel/cache/prefect_poc", entrypoint="worker_poc.py:slow")
from prefect.client.schemas.objects import ConcurrencyLimitConfig, ConcurrencyLimitStrategy
print("slow:", f2.deploy(name="slow", work_pool_name="fw-local", build=False, push=False, concurrency_limit=ConcurrencyLimitConfig(limit=1, collision_strategy=ConcurrencyLimitStrategy.CANCEL_NEW), print_next_steps=False))
EOF
sleep 130
say "停 worker（pid $WPID），跨过 3 个时点"
kill $WPID; sleep 200
say "重启 worker"
nohup $PF worker start --pool fw-local --type process > cache/fw_test/worker2.log 2>&1 &
WPID=$!
sleep 150

say "== 5. CANCEL_NEW：连续触发两次 slow"
$PY - >> $LOG 2>&1 <<'EOF'
import time
from prefect.deployments import run_deployment
a = run_deployment("slow/slow", parameters={"seconds": 60}, timeout=0)
time.sleep(25)
b = run_deployment("slow/slow", parameters={"seconds": 60}, timeout=0)
time.sleep(60)
from prefect import get_client
import asyncio
async def st():
    async with get_client() as c:
        for x in (a, b):
            r = await c.read_flow_run(x.id)
            print("slow run", r.name, r.state_type, r.state_name, (r.state.message or "")[:120])
asyncio.run(st())
EOF

say "== tick 运行记录"
$PY - >> $LOG 2>&1 <<'EOF'
import asyncio
from prefect import get_client
from prefect.client.schemas.filters import DeploymentFilter, DeploymentFilterName
from prefect.client.schemas.sorting import FlowRunSort
async def main():
    async with get_client() as c:
        runs = await c.read_flow_runs(deployment_filter=DeploymentFilter(name=DeploymentFilterName(any_=["tick"])), sort=FlowRunSort.EXPECTED_START_TIME_ASC, limit=40)
        for r in runs:
            st = r.start_time.astimezone().strftime('%H:%M:%S') if r.start_time else '-'
            print(f"  tick plan {r.expected_start_time.astimezone().strftime('%H:%M')} start {st} {r.state_type} {r.state_name}")
        dep = await c.read_deployment_by_name("tick/tick")
        await c.pause_deployment(dep.id)
asyncio.run(main())
EOF
kill $WPID
say "== done"
