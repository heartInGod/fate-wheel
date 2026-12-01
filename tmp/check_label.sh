#!/bin/bash
cd ~/projects/fate-wheel
D="$HOME/logs/fate-wheel/$(date +%F)"
echo "## 全部 KeyError 'label'（含迁移前的日志）"
grep -rn "KeyError: 'label'" "$HOME/logs/fate-wheel" | awk -F: '{print $1}' | sort | uniq -c
grep -rn "盯盘失败" "$HOME/logs/fate-wheel" | head -5
echo; echo "## 上下文"
grep -n -B3 -A25 "盯盘失败" "$D/ops.log" | head -60
echo; echo "## journal traceback"
journalctl -u fw-daemon --since "09:49" --no-pager 2>/dev/null | grep -A30 -m1 Traceback | head -40
echo; echo "## 代码里的 'label'"
grep -rn "\[\"label\"\]\|\['label'\]" src/fw | head -30
echo; echo "## 盯盘失败 出处"
grep -rn "盯盘失败" src/fw
