#!/bin/bash
set -e
cd ~/projects/fate-wheel-ddirs
[ "$(git branch --show-current)" = "feat/external-data-dirs" ] || { echo "不在开发分支，中止"; exit 1; }
git add -A
echo "== 暂存"; git diff --cached --stat | tail -25
git commit -q -F ~/projects/fate-wheel/tmp/ddirs/commit_msg.txt
echo "== 提交"; git log --oneline -2
echo "== worktree 状态"; git status --short
echo "== main 未变"; git -C ~/projects/fate-wheel log --oneline -1 main; git -C ~/projects/fate-wheel branch --show-current
