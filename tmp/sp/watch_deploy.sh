#!/bin/bash
set -e
cd /home/fox/projects/fate-wheel-rts
git add AGENTS.md setup/README.md src/fw/cli.py src/fw/store/ledger.py src/fw/agent/selection.py src/tests/test_fw_system.py
git status --short | grep -v '^??' || true
git commit -q -m "feat(store): fw store watch add|rm|list 手工加入 / 移出自选股（来源 manual），周度选股整体替换时保留手工加入的股票"
git log --oneline -1
cd /home/fox/projects/fate-wheel
git merge --ff-only -q feat/real_time_signal
git log --oneline -1
echo "== test"
.venv/bin/python main.py test 2>&1 | tail -4
