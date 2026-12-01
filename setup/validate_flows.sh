#!/bin/bash
# 业务流程实跑（隔离环境：FW_SYSTEM_CONFIG 指向 cache/fw_test/system.json，数据与 fw.db 写 cache/fw_test/）。
# 用 `fw ctl run --local` 在本进程里跑，与正在运行的 fw-daemon 互不影响（不经命令队列、不占 8765 端口）。会真实联网采集。
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
export PATH="$HOME/.local/bin:$HOME/.minimax-code/bin:$PATH"
export FW_SYSTEM_CONFIG=$ROOT/cache/fw_test/system.json
export TZ=Asia/Shanghai
PY=.venv/bin/python
LOG=cache/fw_test/flows.log
mkdir -p cache/fw_test
[ -f "$FW_SYSTEM_CONFIG" ] || cat > "$FW_SYSTEM_CONFIG" <<EOF
{"mode": "shadow", "daily_dir": "cache/fw_test/daily", "shadow_dir": "cache/fw_test/shadow", "db_path": "cache/fw_test/fw.db", "log_dir": "cache/fw_test/logs"}
EOF
: > $LOG
say(){ echo "[$(date +%H:%M:%S)] $*" | tee -a $LOG; }

say "== 1. premarket（11-27 回放，force，不调 LLM）"
$PY main.py ctl run premarket --local --date 2026-11-27 --force --no-llm >> $LOG 2>&1; say "rc=$?"

say "== 2. intraday（11-27 14:45 回放，force，不调 LLM）"
$PY main.py ctl run intraday --local --date 2026-11-27 --slot 14:45 --force --no-llm >> $LOG 2>&1; say "rc=$?"

say "== 3. 非强制运行周六日期：应被守卫跳过"
$PY main.py ctl run premarket --local --date 2026-11-28 >> $LOG 2>&1; say "rc=$?"

$PY - >> $LOG 2>&1 <<'EOF'
import os, sys
sys.path.insert(0, "src")
import fw
from fw.store import db, records
with db.session() as conn:
    for d in ("2026-11-27", "2026-11-28"):
        for r in records.runs_on(conn, d):
            print(d, r["flow"], r["status"], r["run_id"], (r["summary"] or "")[:80])
            for s in db.rows(conn, "SELECT step, attempt, status, started_at, ended_at, error FROM job_steps WHERE run_id=? ORDER BY started_at", (r["run_id"],)):
                print(f"   {s['step']:22s} #{s['attempt']} {s['status']:9s} {s['started_at'][11:19]}–{(s['ended_at'] or '')[11:19]} {(s['error'] or '')[:100]}")
EOF
say "== done（明细见 $LOG）"
