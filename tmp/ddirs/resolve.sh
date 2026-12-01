#!/bin/bash
set -e
cd ~/projects/fate-wheel-ddirs
[ "$(git branch --show-current)" = "feat/external-data-dirs" ] || { echo "不在开发分支"; exit 1; }
git rm -q setup/shadow.py
echo "== 剩余未合并"; git diff --name-only --diff-filter=U
echo "== 合并后仍引用影子后台的位置"; grep -rn "shadow\.py\|fw-daemon-shadow\|migrate_data_dirs" --include='*.py' --include='*.md' --include='*.sh' --include='*.json' --include='*.service' . | grep -v '^./docs/refactor/' || true
echo "== 暂存（合并结果相对开发分支）"; git diff --cached --stat
