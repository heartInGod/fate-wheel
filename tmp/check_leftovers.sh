#!/bin/bash
cd ~/projects/fate-wheel
export PATH="$HOME/.local/bin:$PATH"
echo "## git"; git branch --show-current; git status --short; git diff --stat | tail -5
echo; echo "## git diff (.gitignore, config/monitor.json)"; git diff .gitignore config/monitor.json | head -60
echo; echo "## 旧路径残留引用 (data/fw.db, 项目内 logs/)"
grep -rnE 'data/fw\.db|ROOT */ *"logs"|\bROOT\b.*logs' --include=*.py --include=*.sh --include=*.md --include=*.json --include=*.service --include=*.js --include=*.html . 2>&1 | grep -vE '^\./(\.venv|node_modules|cache|tmp|\.git)/' | head -40
echo; echo "## 旧位置是否还有残留"; ls -la data/fw.db* logs 2>&1 | head; ls data | head -30
echo; echo "## systemd 单元 / crontab"
grep -nE 'WorkingDirectory|ExecStart|fw\.db|logs|Environment' /etc/systemd/system/fw-daemon.service 2>&1
crontab -l 2>&1 | head -20
echo; echo "## 新库状态"
cat > /tmp/fw_chk.py <<'EOF'
import sqlite3, os
c = sqlite3.connect("file:" + os.path.expanduser("~/db/fate-wheel/fw.db") + "?mode=ro", uri=True)
print("quick_check:", c.execute("pragma quick_check").fetchone()[0])
for t in ("holdings", "operations", "watchlist", "account_snapshots", "decisions", "advices", "notifications"):
    print("  ", t, c.execute(f"select count(*) from [{t}]").fetchone()[0])
print("recent job_runs:")
for r in c.execute("select run_id, status, started_at from job_runs order by started_at desc limit 8"):
    print("  ", r)
EOF
.venv/bin/python /tmp/fw_chk.py
echo; echo "## fw ctl status"; fw ctl status 2>&1 | head -60
echo; echo "## 今天日志里的错误"
D="$HOME/logs/fate-wheel/$(date +%F)"; ls "$D" | head -20
grep -rniE 'Traceback|ERROR|CRITICAL|database is locked|no such table' "$D" 2>/dev/null | grep -v from-project | tail -15
