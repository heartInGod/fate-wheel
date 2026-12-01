#!/bin/bash
cd ~/projects/fate-wheel
cat > /tmp/fw_count.py <<'EOF'
import sqlite3, sys
c = sqlite3.connect("file:" + sys.argv[1] + "?mode=ro", uri=True)
for (t,) in c.execute("select name from sqlite_master where type='table' order by name"):
    print(f"  {t:30s} {c.execute(f'select count(*) from [{t}]').fetchone()[0]}")
EOF
for f in data/fw.db ~/db/fate-wheel/fw.db; do echo "== $f"; .venv/bin/python /tmp/fw_count.py "$f"; done
echo
git show --stat 659fbcc | head -40
echo
ls ~/logs/fate-wheel/ 2>&1; ls -d logs 2>&1
systemctl --user status fw-daemon 2>&1 | head -5 || systemctl status fw-daemon 2>&1 | head -5
