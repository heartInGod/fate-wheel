#!/bin/bash
cd ~/projects/fate-wheel
grep -nE "def (load_day|save|start_day|should_fire|take_for_run|feed|_restore|link_events)|monitor_events|label" src/fw/monitor.py | head -60
echo; echo "## monitor_events 表结构与今日行"
cat > /tmp/fw_me.py <<'EOF'
import sqlite3, os
c = sqlite3.connect("file:" + os.path.expanduser("~/db/fate-wheel/fw.db") + "?mode=ro", uri=True)
print([r[1] for r in c.execute("pragma table_info(monitor_events)")])
c.row_factory = sqlite3.Row
for r in c.execute("select * from monitor_events order by rowid desc limit 8"):
    print({k: str(r[k])[:60] for k in r.keys()})
EOF
.venv/bin/python /tmp/fw_me.py
