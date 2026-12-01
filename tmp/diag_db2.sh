#!/bin/bash
cd ~/projects/fate-wheel
systemctl status fw-daemon --no-pager 2>&1 | head -6
echo
cat > /tmp/fw_new.py <<'EOF'
import sqlite3, os
c = sqlite3.connect("file:" + os.path.expanduser("~/db/fate-wheel/fw.db") + "?mode=ro", uri=True)
c.row_factory = sqlite3.Row
for t in ["job_runs", "decisions", "advices", "notifications", "meta"]:
    cols = [r[1] for r in c.execute(f"pragma table_info([{t}])")]
    print("==", t, cols[:8])
    for r in c.execute(f"select * from [{t}] limit 15"):
        print("  ", {k: (str(r[k])[:40]) for k in cols[:7]})
EOF
.venv/bin/python /tmp/fw_new.py
echo
sed -n 1,136p setup/migrate_data_dirs.sh
