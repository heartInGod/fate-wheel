#!/bin/bash
set -e
cd /home/fox/projects/fate-wheel
git fetch origin 2>&1 | tail -2
git rev-list --left-right --count main...origin/main
git log --oneline -1 feat/real_time_signal
git push origin main feat/real_time_signal 2>&1 | tail -8
git fetch origin -q
git status -sb | head -1
git rev-parse --short origin/main origin/feat/real_time_signal
