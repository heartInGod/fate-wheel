#!/bin/bash
cd ~/projects/fate-wheel-fix-label
PY=~/projects/fate-wheel/.venv/bin/python
export PYTHONPATH="$PWD/src"
echo "## 1. 带修复：monitor 测试"
$PY -m unittest src.tests.test_fw_monitor 2>&1 | tail -4 || true
(cd src/tests && $PY -m unittest test_fw_monitor 2>&1 | tail -4)
echo "## 2. 撤掉修复（应失败）"
git stash push -q -- src/fw/monitor.py
(cd src/tests && $PY -m unittest test_fw_monitor.MonitorStateTest.test_save_restore_and_evaluate 2>&1 | tail -4)
git stash pop -q
git diff --stat src/fw/monitor.py
echo "## 3. 全量 test"
$PY main.py test > /tmp/fw_fulltest.log 2>&1; echo "rc=$?"
tail -6 /tmp/fw_fulltest.log
grep -E "^(FAIL|ERROR):" /tmp/fw_fulltest.log | head -20
