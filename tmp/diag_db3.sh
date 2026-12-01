#!/bin/bash
cd ~/projects/fate-wheel
cat > /tmp/fw_cmp.py <<'EOF'
import sqlite3, os
new = sqlite3.connect("file:" + os.path.expanduser("~/db/fate-wheel/fw.db") + "?mode=ro", uri=True)
old = sqlite3.connect("file:data/fw.db?mode=ro", uri=True)
print("new job_runs:")
for r in new.execute("select run_id, status from job_runs"):
    o = old.execute("select status from job_runs where run_id=?", (r[0],)).fetchone()
    print("  ", r, "old:", o)
print("old latest runs:")
for r in old.execute("select run_id, status, started_at from job_runs order by started_at desc limit 6"):
    print("  ", r)
print("notif status:", list(new.execute("select status, sent_at from notifications")) if 'sent_at' in [c[1] for c in new.execute("pragma table_info(notifications)")] else list(new.execute("select status from notifications")))
EOF
.venv/bin/python /tmp/fw_cmp.py
grep -n "intraday" src/fw/flows/schedule.py | head
