#!/bin/bash
set -e
cd /home/fox/projects/fate-wheel
git log --oneline -3 main
git status --short | grep -v '^?? tmp/' || true
echo "== running jobs"
fw ctl status 2>&1 | grep -iE "running|运行中|premarket|盘前" | head -12
cd /home/fox/projects/fate-wheel-rts
git rebase -q main
git log --oneline -3
cd /home/fox/projects/fate-wheel
git merge --ff-only -q feat/real_time_signal
git log --oneline -1
echo "== test"
.venv/bin/python main.py test 2>&1 | tail -4
