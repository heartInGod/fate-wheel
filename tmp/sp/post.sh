#!/bin/bash
cd /home/fox/projects/fate-wheel
sleep 20
echo "== services"; systemctl is-active fw-daemon fw-prefect-server fw-prefect-worker fw-web fw-daemon-shadow | paste -sd' '
echo "== sched.log"; tail -15 logs/$(date +%F)/sched.log
echo "== ctl status"
fw ctl status > tmp/sp/ctl.json 2>&1
.venv/bin/python - <<'EOF'
import json
d = json.load(open("tmp/sp/ctl.json"))
print("daemon", {k: d["schedule"]["daemon"].get(k) for k in ("alive", "pid", "running")} if "schedule" in d else list(d))
for j in d.get("schedule", {}).get("jobs", []):
    print(" ", j)
for r in d.get("runs", [])[-8:]:
    print(" run", r.get("flow"), r.get("trigger"), r.get("status"), r.get("started_at"), r.get("ended_at"))
print("bad", d.get("bad_steps") or d.get("failed_steps"))
EOF
.venv/bin/python -c "import prefect" 2>&1 | tail -1
