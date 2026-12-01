#!/bin/bash
set -e
cd /home/fox/projects/fate-wheel-rts
git add src/tests/fw_testbase.py
git commit -q -m "test: 测试的按天日志（sched.log 等）写临时目录，不再混进线上 logs/"
git log --oneline -1
cd /home/fox/projects/fate-wheel
git merge --ff-only -q feat/real_time_signal
git log --oneline -1
f=logs/$(date +%F)/sched.log
before=$(wc -l < $f)
.venv/bin/python main.py test 2>&1 | grep -E "^(Ran|OK|FAILED)|(FAIL|ERROR):" | tail -5
after=$(wc -l < $f)
echo "sched.log lines before=$before after=$after"
systemctl is-active fw-daemon
