#!/bin/bash
cd /home/fox/projects/fate-wheel
.venv/bin/python - <<'EOF'
import sqlite3
c = sqlite3.connect("data/fw.db")
for r in c.execute("SELECT run_id, flow, status, started_at, ended_at, substr(summary,1,200) FROM job_runs WHERE started_at >= '2026-11-30T17:00' ORDER BY started_at"):
    print(r)
EOF
journalctl -u fw-prefect-worker --since "19:40" --no-pager 2>/dev/null | grep -iE "error|fail|crash|Traceback|Completed|maintenance" | tail -15
tail -5 logs/$(date +%F)/sched.log 2>/dev/null
