#!/bin/bash
cd ~/projects/fate-wheel
.venv/bin/python main.py test > /tmp/fw_basetest.log 2>&1; echo "main rc=$?"
grep -E "^Ran|^FAILED|^OK" /tmp/fw_basetest.log
grep -E "^(FAIL|ERROR):" /tmp/fw_basetest.log | sort > /tmp/base.txt
grep -E "^(FAIL|ERROR):" /tmp/fw_fulltest.log | sort > /tmp/wt.txt
echo "只在 worktree 失败: $(comm -13 /tmp/base.txt /tmp/wt.txt | wc -l)"; comm -13 /tmp/base.txt /tmp/wt.txt | head -30
echo "只在 main 失败:"; comm -23 /tmp/base.txt /tmp/wt.txt
echo "## worktree 缺的未跟踪配置"
for d in config data/config; do diff <(cd ~/projects/fate-wheel/$d && ls) <(cd ~/projects/fate-wheel-fix-label/$d 2>/dev/null && ls); done
grep -m3 -B2 "FileNotFoundError\|No such file" /tmp/fw_fulltest.log | head -12
