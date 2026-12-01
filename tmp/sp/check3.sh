#!/bin/bash
cd /home/fox/projects/fate-wheel
sleep 25
f=logs/$(date +%F)/sched.log
echo "== test-looking lines"; grep -nE " (fa|fb) |测试股|202611271" $f | tail -12
fw ctl status > tmp/sp/ctl3.json 2>&1
.venv/bin/python -c "import json;print(json.load(open('tmp/sp/ctl3.json'))['daemon'].get('monitor'))"
.venv/bin/python - <<'EOF'
import sqlite3
c = sqlite3.connect("data/fw.db")
print(c.execute("SELECT count(*) FROM job_runs WHERE run_id LIKE '%202611271012-sig%' OR run_id LIKE 'fw-fa-%' OR run_id LIKE 'fw-fb-%'").fetchall())
print(c.execute("SELECT count(*) FROM monitor_events").fetchall())
EOF
