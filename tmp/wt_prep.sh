#!/bin/bash
cd ~/projects/fate-wheel
git branch -a | head -20
git worktree list
echo ---
ls src/tests | grep -i monitor
grep -n "load_day\|should_fire\|def test" src/tests/test_fw_monitor*.py | head -50
echo ---
grep -n "\"test\"\|def cmd_test\|unittest" main.py src/fw/cli*.py 2>/dev/null | head
