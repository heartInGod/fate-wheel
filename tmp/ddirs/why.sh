#!/bin/bash
cd ~/projects/fate-wheel-ddirs || exit 1
/home/fox/projects/fate-wheel/.venv/bin/python main.py test 2>&1 | grep -E 'Error:|No such file' | sort | uniq -c | sort -rn | head -8
T=$(ls -d ~/.fate-wheel/trash/ddirs-test-* | tail -1)
[ -d ~/logs/fate-wheel ] && mv ~/logs/fate-wheel "$T/final"
echo "== 家目录"; ls -A ~/logs ~/db
echo "== 线上工作区"; git -C ~/projects/fate-wheel branch --show-current; git -C ~/projects/fate-wheel status --short
