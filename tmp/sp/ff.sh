#!/bin/bash
cd /home/fox/projects/fate-wheel
f=docs/refactor/single_process_daemon_design.md
if git cat-file -e origin/main:$f 2>/dev/null; then
  if git show origin/main:$f | cmp -s - $f; then echo "SAME"; mv $f tmp/sp/old_design.md; else echo "DIFF"; git show origin/main:$f | diff - $f | head -20; mv $f tmp/sp/old_design.md; fi
fi
git merge --ff-only origin/main 2>&1 | tail -3
git worktree prune -v
git status -sb | head
git log --oneline -6
git diff --stat 7c082bc HEAD | tail -40
