#!/bin/bash
cd ~/projects/fate-wheel-ddirs || exit 1
/home/fox/projects/fate-wheel/.venv/bin/python main.py test 2>&1 | tee /tmp/ddirs_merge_full.txt | grep -E '^(FAIL|ERROR):' | sort > /tmp/ddirs_merge.txt
tail -3 /tmp/ddirs_merge_full.txt
T=~/.fate-wheel/trash/ddirs-test-merge-$(date +%H%M%S)
[ -d ~/logs/fate-wheel ] && { mkdir -p "$T"; mv ~/logs/fate-wheel "$T/"; }
[ -d logs ] && { mkdir -p "$T"; mv logs "$T/project-logs"; }
echo "before=$(wc -l < /tmp/ddirs_new.txt) after=$(wc -l < /tmp/ddirs_merge.txt)"
diff /tmp/ddirs_new.txt /tmp/ddirs_merge.txt && echo IDENTICAL
set -e
git commit -q --no-edit
echo "== 提交"; git log --oneline --graph -4
git status --short
ls -A ~/logs ~/db
