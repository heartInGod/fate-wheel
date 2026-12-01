#!/bin/bash
# 对比 feat/external-data-dirs 改动前后的测试失败清单（同一 worktree，git stash 切换）
cd ~/projects/fate-wheel-ddirs || exit 1
PY=/home/fox/projects/fate-wheel/.venv/bin/python
T=~/.fate-wheel/trash/ddirs-test-$(date +%H%M%S); mkdir -p "$T"
echo "== 首轮测试写进 ~/logs/fate-wheel 的内容"; find ~/logs/fate-wheel | head -20
mv ~/logs/fate-wheel "$T/round1"   # 只含首轮测试产物（线上日志尚未迁移，此目录此前不存在）；挪到 trash 不删除
$PY main.py test 2>&1 | grep -E '^(FAIL|ERROR):' | sort > /tmp/ddirs_new.txt
echo "== 改动后测试写进 ~/logs/fate-wheel："; find ~/logs/fate-wheel 2>/dev/null | head -20
[ -d ~/logs/fate-wheel ] && mv ~/logs/fate-wheel "$T/new"
git stash -q
$PY main.py test 2>&1 | grep -E '^(FAIL|ERROR):' | sort > /tmp/ddirs_base.txt
echo "== 基线（改动前）测试写进项目内 logs/："; find logs 2>/dev/null | head -20
[ -d logs ] && mv logs "$T/base"
git stash pop -q
git status --short | head -3
echo "base=$(wc -l < /tmp/ddirs_base.txt) new=$(wc -l < /tmp/ddirs_new.txt)"
echo "== diff"; diff /tmp/ddirs_base.txt /tmp/ddirs_new.txt && echo IDENTICAL
