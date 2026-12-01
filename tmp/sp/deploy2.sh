#!/bin/bash
cd /home/fox/projects/fate-wheel
fw start 2>&1 | tail -5
sleep 15
systemctl is-active fw-daemon
curl -s http://127.0.0.1:8765/api/health; echo
tail -6 logs/$(date +%F)/sched.log
fw ctl status > tmp/sp/ctl2.json 2>&1
.venv/bin/python - <<'EOF'
import json
d = json.load(open("tmp/sp/ctl2.json"))
dm = d["daemon"]
print("alive", dm.get("alive"), "pid", dm.get("pid"), "started", dm.get("started_at"))
print("monitor", dm.get("monitor"))
for j in d["jobs"]:
    if j["job"] == "intraday": print(j)
EOF
.venv/bin/python main.py monitor check 2>&1 | head -3
journalctl -u fw-daemon --since "-2min" --no-pager | grep -iE "error|traceback|盯盘" | tail -5
