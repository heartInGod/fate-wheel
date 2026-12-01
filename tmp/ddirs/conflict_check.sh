#!/bin/bash
cd ~/projects/fate-wheel-ddirs || exit 1
echo "== 分支"; git branch --show-current
echo "== worktree 状态"; git status --short
echo "== main 最新"; git log --oneline -3 main
echo "== merge-base"; git merge-base main HEAD
echo "== 开发分支独有提交"; git log --oneline main..HEAD
echo "== main 上开发分支没有的提交"; git log --oneline HEAD..main
echo "== main 这些提交改动的文件"; git diff --stat HEAD...main | tail -20
echo "== 试合并（不落盘）"; git --version; git merge-tree --write-tree --name-only HEAD main 2>&1 | head -30
echo "== 线上工作区"; git -C ~/projects/fate-wheel branch --show-current; git -C ~/projects/fate-wheel status --short
echo "== 当前时间与运行中作业"; date '+%F %T %u'
/home/fox/projects/fate-wheel/.venv/bin/python /home/fox/projects/fate-wheel/main.py ctl status 2>&1 | head -20
