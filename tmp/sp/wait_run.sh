cd /home/fox/projects/fate-wheel
for i in $(seq 1 240); do
  s=$(.venv/bin/python -c "import sqlite3;c=sqlite3.connect('data/fw.db');r=c.execute(\"SELECT status FROM job_runs WHERE run_id='fw-premarket-202612010854-m1'\").fetchone();print(r[0] if r else '')")
  [ "$s" != "running" ] && break
  sleep 15
done
date +%H:%M:%S; echo "run status: $s"
bash tmp/sp/steps.sh
fw ctl decisions 2>&1 | tail -40
fw ctl status 2>&1 | grep -A6 '"notifications"'
