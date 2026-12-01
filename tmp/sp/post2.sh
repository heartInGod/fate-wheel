#!/bin/bash
cd /home/fox/projects/fate-wheel
.venv/bin/python - <<'EOF'
import json, sqlite3
c = sqlite3.connect("data/fw.db")
for r in c.execute("SELECT step, attempt, status, substr(summary,1,300), error FROM job_steps WHERE run_id='fw-maintenance-202611302000'"):
    print(r)
d = json.load(open("tmp/sp/ctl.json"))
print("daemon", {k: d["daemon"].get(k) for k in ("alive", "pid", "running")} if isinstance(d.get("daemon"), dict) else d.get("daemon"))
for j in d["jobs"]:
    print(" ", j)
EOF
.venv/bin/python -c "import prefect; print('prefect still', prefect.__version__)" 2>&1 | tail -1
ls -la ~/.fate-wheel/backup 2>/dev/null | tail -3
