#!/bin/bash
# 业务 flow 实跑（隔离 Prefect 环境；数据写 cache/fw_test/）。前提：server 在跑。
ROOT=/home/fox/projects/fate-wheel
cd "$ROOT"
export PATH="$HOME/.local/bin:$HOME/.minimax-code/bin:$PATH"
export PREFECT_HOME=$HOME/.fate-wheel/prefect-test
export PREFECT_API_URL=http://127.0.0.1:4200/api
export FW_SYSTEM_CONFIG=$ROOT/cache/fw_test/system.json
export PYTHONPATH=$ROOT/src
export TZ=Asia/Shanghai
PY=.venv/bin/python
PF=.venv/bin/prefect
LOG=cache/fw_test/prefect_flows.log
: > $LOG
say(){ echo "[$(date +%H:%M:%S)] $*" | tee -a $LOG; }
curl -sf http://127.0.0.1:4200/api/health >/dev/null || { say "server 不在"; exit 1; }
$PY main.py flows deploy --paused >> $LOG 2>&1; say "deploy rc=$?"
nohup $PF worker start --pool fw-local --type process > cache/fw_test/worker3.log 2>&1 &
WPID=$!
sleep 12

say "== 1. premarket（11-27 回放，force，不调 LLM）"
$PY - >> $LOG 2>&1 <<'EOF'
import asyncio
from prefect.deployments import run_deployment
from prefect.client.orchestration import get_client
from prefect.client.schemas.filters import FlowRunFilter, FlowRunFilterId
fr = run_deployment("premarket/premarket", parameters={"trade_date": "2026-11-27", "force": True, "decide_llm": False}, timeout=1800, poll_interval=10)
print("premarket state:", fr.state.type, (fr.state.message or "")[:300])
async def tasks():
    async with get_client() as c:
        trs = await c.read_task_runs(flow_run_filter=FlowRunFilter(id=FlowRunFilterId(any_=[fr.id])))
        for t in sorted(trs, key=lambda t: t.start_time or t.expected_start_time):
            dur = (t.end_time - t.start_time).total_seconds() if t.end_time and t.start_time else None
            st = t.start_time.astimezone().strftime('%H:%M:%S') if t.start_time else '-'
            print(f"  task {t.name:22s} start {st} {t.state_type} runs={t.run_count} {dur and round(dur,1)}s")
asyncio.run(tasks())
EOF

say "== 2. intraday（11-27 14:45 回放，force，不调 LLM）"
$PY - >> $LOG 2>&1 <<'EOF'
from prefect.deployments import run_deployment
fr = run_deployment("intraday/intraday", parameters={"trade_date": "2026-11-27", "slot": "14:45", "force": True, "decide_llm": False}, timeout=900, poll_interval=5)
print("intraday state:", fr.state.type, (fr.state.message or "")[:300])
EOF

say "== 3. 非强制运行周六日期：应被守卫跳过"
$PY - >> $LOG 2>&1 <<'EOF'
from prefect.deployments import run_deployment
fr = run_deployment("premarket/premarket", parameters={"trade_date": "2026-11-28"}, timeout=180, poll_interval=3)
print("guard state:", fr.state.type, (fr.state.message or "")[:200])
import fw
from fw.store import db, records
with db.session() as conn:
    print("job_runs 11-27:", [(r['flow'], r['status']) for r in records.runs_on(conn, "2026-11-27")])
    print("job_runs 11-28:", [(r['flow'], r['status'], (r['summary'] or '')[:60]) for r in records.runs_on(conn, "2026-11-28")])
EOF
$PY main.py ctl status >> $LOG 2>&1
kill $WPID
say "== done"
