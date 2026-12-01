#!/bin/bash
set -e
cd ~/projects/fate-wheel-ddirs
[ "$(git branch --show-current)" = "feat/external-data-dirs" ] || { echo "不在开发分支，中止"; exit 1; }
[ -z "$(git status --porcelain)" ] || { echo "worktree 不干净，中止"; git status --short; exit 1; }
git fetch -q origin
echo "== 远端开发分支有、本地没有的提交（应为空）"; git log --oneline HEAD..origin/feat/external-data-dirs
echo "== origin/main 有、本地没有的提交（应为空）"; git log --oneline HEAD..origin/main
echo "== 将推送"; git log --oneline origin/feat/external-data-dirs..HEAD
if [ -n "$(git log --oneline HEAD..origin/feat/external-data-dirs)" ]; then echo "远端开发分支有新提交，不推送"; exit 1; fi
git push origin feat/external-data-dirs 2>&1
echo "== 推送后"; git status -sb | head -1
git log --oneline -1 origin/feat/external-data-dirs
echo "== main 未动"; git log --oneline -1 main; git log --oneline -1 origin/main
