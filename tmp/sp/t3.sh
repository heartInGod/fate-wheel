#!/bin/bash
cd /home/fox/projects/fate-wheel
export FW_TEST_ONLY=1
tmp/venv-new/bin/python -m unittest src.tests.test_fw_monitor 2>&1 | grep -vE "^\s*$" | tail -15
echo "== full"
tmp/venv-new/bin/python main.py test 2>&1 | grep -E "^(Ran|OK|FAILED)|(FAIL|ERROR):" | tail -30
