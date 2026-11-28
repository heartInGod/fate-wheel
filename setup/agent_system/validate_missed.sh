#!/bin/bash
# worker 真正掉线（kill -9）时的补跑行为；之后重跑业务 flow 验证
ROOT=/home/fox/projects/fate-wheel
cd "$ROOT"
export PREFECT_HOME=$HOME/.fate-wheel/prefect-test
export PREFECT_API_URL=http://127.0.0.1:4200/api
export FW_SYSTEM_CONFIG=$ROOT/cache/fw_test/system.json
export TZ=Asia/Shanghai
PY=.venv/bin/python
PF=.venv/bin/prefect
LOG=cache/fw_test/missed.log
: > $LOG
say(){ echo "[$(date +%H:%M:%S)] $*" | tee -a $LOG; }
pkill -9 -f "prefect worker start" ; sleep 2
if ! curl -sf http://127.0.0.1:4200/api/health >/dev/null; then
  say "server 重启"
  nohup $PF server start --host 127.0.0.1 --port 4200 > cache/fw_test/server2.log 2>&1 &
  for i in $(seq 1 60); do curl -sf http://127.0.0.1:4200/api/health >/dev/null && break; sleep 2; done
fi
say "workers: $(pgrep -f 'prefect worker start' | wc -l)"
$PY - >> $LOG 2>&1 <<'EOF'
import asyncio
from prefect import get_client
async def m():
    async with get_client() as c:
        dep = await c.read_deployment_by_name("tick/tick")
        await c.resume_deployment(dep.id)
        print("tick resumed")
asyncio.run(m())
EOF
nohup $PF worker start --pool fw-local --type process > cache/fw_test/worker_m1.log 2>&1 &
sleep 100
say "kill -9 worker"
pkill -9 -f "prefect worker start"; sleep 2
say "workers after kill: $(pgrep -f 'prefect worker start' | wc -l)"
sleep 230
say "重启 worker"
nohup $PF worker start --pool fw-local --type process > cache/fw_test/worker_m2.log 2>&1 &
sleep 120
$PY - >> $LOG 2>&1 <<'EOF'
import asyncio, datetime as dt
from prefect import get_client
from prefect.client.schemas.filters import DeploymentFilter, DeploymentFilterName, FlowRunFilter, FlowRunFilterExpectedStartTime
from prefect.client.schemas.sorting import FlowRunSort
async def main():
    async with get_client() as c:
        since = dt.datetime.now(dt.timezone.utc) - dt.timedelta(minutes=9)
        runs = await c.read_flow_runs(deployment_filter=DeploymentFilter(name=DeploymentFilterName(any_=["tick"])),
                                      flow_run_filter=FlowRunFilter(expected_start_time=FlowRunFilterExpectedStartTime(after_=since)),
                                      sort=FlowRunSort.EXPECTED_START_TIME_ASC, limit=20)
        now = dt.datetime.now(dt.timezone.utc)
        for r in runs:
            if r.expected_start_time > now:
                continue
            st = r.start_time.astimezone().strftime('%H:%M:%S') if r.start_time else '-'
            print(f"  tick plan {r.expected_start_time.astimezone().strftime('%H:%M')} start {st} {r.state_type} {r.state_name}")
        dep = await c.read_deployment_by_name("tick/tick")
        await c.pause_deployment(dep.id)
asyncio.run(main())
EOF
pkill -9 -f "prefect worker start"
say "== 业务 flow"
bash setup/agent_system/validate_flows.sh
pkill -9 -f "prefect worker start"
say "== done"
