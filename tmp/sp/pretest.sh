#!/bin/bash
cd /home/fox/projects/fate-wheel-rts
echo "== rts worktree tests"
/home/fox/projects/fate-wheel/tmp/venv-new/bin/python main.py test 2>&1 | grep -E "^(Ran|OK|FAILED)|(FAIL|ERROR):" | tail -5
cd /home/fox/projects/fate-wheel
echo "== prod main tests (new deps env)"
tmp/venv-new/bin/python main.py test 2>&1 | grep -E "^(Ran|OK|FAILED)|(FAIL|ERROR):" | tail -5
