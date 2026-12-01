#!/bin/bash
set -e
cd /home/fox/projects/fate-wheel-rts
git add main.py schemas/decision_context.schema.json setup/gen_schemas.py src/fw/agent/context.py src/fw/daemon.py src/fw/flows/flows.py src/fw/flows/runner.py src/fw/flows/schedule.py src/fw/webapp.py src/tests/test_fw_daemon.py config/monitor.json docs/refactor/realtime_monitor_design.md src/fw/monitor.py src/fw/store/migrations/004_monitor.sql src/tests/test_fw_monitor.py
git status --short
git commit -q -m "feat(monitor): 实时盯盘——盘中每分钟采样持仓+自选的行情与主力资金，领先上涨/持仓风险/大盘规则成立后插入盘中分析（trigger=signal）；固定时点改为每 30 分钟；阈值在 config/monitor.json；事件入库 monitor_events 并在收盘回填事后收益"
git log --oneline -1
cd /home/fox/projects/fate-wheel
git merge --ff-only feat/real_time_signal
git log --oneline -1
git status -sb | head -3
echo "== tests (prod .venv)"
.venv/bin/python main.py test 2>&1 | grep -E "^(Ran|OK|FAILED)|(FAIL|ERROR):" | tail -8
