#!/bin/bash
cd ~/projects/fate-wheel-ddirs || exit 1
G=$(git rev-parse --git-dir)
echo "git-dir=$G"
for f in MERGE_HEAD MERGE_MSG CHERRY_PICK_HEAD REVERT_HEAD rebase-merge rebase-apply AUTO_MERGE ORIG_HEAD; do
  [ -e "$G/$f" ] && { echo "== $f"; [ -f "$G/$f" ] && head -5 "$G/$f"; [ -d "$G/$f" ] && ls "$G/$f" && cat "$G/$f/head-name" "$G/$f/onto" 2>/dev/null; }
done
echo "== MERGE_HEAD 是哪个分支"; [ -e "$G/MERGE_HEAD" ] && git branch -a --contains "$(cat $G/MERGE_HEAD)" | head; [ -e "$G/MERGE_HEAD" ] && git log --oneline -5 "$(cat $G/MERGE_HEAD)"
echo "== reflog"; git reflog -8 --date=iso
echo "== 状态"; git status
echo "== 冲突文件三方"; git ls-files -u
echo "== 对方删除 shadow.py 的提交"; [ -e "$G/MERGE_HEAD" ] && git log --oneline -3 "$(cat $G/MERGE_HEAD)" -- setup/shadow.py setup/systemd/fw-daemon-shadow.service
echo "== 线上 .gitignore 改动"; git -C ~/projects/fate-wheel diff .gitignore
