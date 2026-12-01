cd /home/fox/projects/fate-wheel
.venv/bin/python - <<'EOF'
import sqlite3
c = sqlite3.connect("data/fw.db"); c.row_factory = sqlite3.Row
for r in c.execute("SELECT step, status, started_at, ended_at, substr(COALESCE(error,''),1,120) e FROM job_steps WHERE run_id='fw-premarket-202612010854-m1' ORDER BY started_at"):
    print(r["step"], r["status"], (r["started_at"] or "")[11:19], (r["ended_at"] or "")[11:19], r["e"])
EOF
