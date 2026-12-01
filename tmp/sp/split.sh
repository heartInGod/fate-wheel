#!/bin/bash
set -e
cd /home/fox/projects/fate-wheel
FILES="main.py schemas/decision_context.schema.json setup/gen_schemas.py src/fw/agent/context.py src/fw/daemon.py src/fw/flows/flows.py src/fw/flows/runner.py src/fw/flows/schedule.py src/fw/webapp.py src/tests/test_fw_daemon.py config/monitor.json docs/refactor/realtime_monitor_design.md src/fw/monitor.py src/fw/store/migrations/004_monitor.sql src/tests/test_fw_monitor.py"
mkdir -p tmp/sp/backup_rts && tar czf tmp/sp/backup_rts/rts_$(date +%H%M%S).tgz $FILES
git stash push -u -m rts-monitor -- $FILES
echo "== prod status after stash"; git status --short
git checkout main
git merge --ff-only origin/main
git log --oneline -1
git worktree add ../fate-wheel-rts feat/real_time_signal
cd ../fate-wheel-rts
git stash pop
echo "== worktree status"; git status --short
git log --oneline -1
