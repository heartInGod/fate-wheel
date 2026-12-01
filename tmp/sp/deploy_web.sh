#!/bin/bash
set -e
cd /home/fox/projects/fate-wheel-rts
git add web/README.md web/console.html web/settings.js web/style.css web/cfgform.js web/cfglabels.js
git status --short
git commit -q -m "feat(web): 配置表格模式中文化——字段名 / 取值 / 说明里的参数名显示中文（web/cfglabels.js）；对象列表（关注分组、信号注册表、政策事件）渲染成表，时段与小映射用专门单元格，不再落回 JSON；所有配置默认表格模式"
git log --oneline -1
cd /home/fox/projects/fate-wheel
git merge --ff-only -q feat/real_time_signal
git log --oneline -1
git status --short | grep -v '^?? tmp/' || true
echo "== live check"
curl -s -o /dev/null -w "cfglabels.js %{http_code}\n" http://127.0.0.1:8765/web/cfglabels.js
curl -s http://127.0.0.1:8765/web/console.html | grep -c cfglabels.js
curl -s http://127.0.0.1:8765/web/cfgform.js | grep -c "smallMap"
systemctl is-active fw-daemon
