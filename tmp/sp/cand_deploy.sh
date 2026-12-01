#!/bin/bash
set -e
cd /home/fox/projects/fate-wheel-rts/web
node --check app.js && echo "js ok"
cd /home/fox/projects/fate-wheel-rts
python3 -m py_compile src/fw/cands.py src/fw/cli.py src/fw/console.py src/fw/webapp.py src/fw/engine/core_value.py main.py && echo "py ok"
git add AGENTS.md main.py setup/README.md web/README.md web/app.js web/style.css src/fw/cands.py src/fw/cli.py src/fw/console.py src/fw/webapp.py src/fw/engine/core_value.py src/tests/test_fw_system.py
git status --short | grep -v '^??' || true
git commit -q -m "feat(cand): 手工候选名单——fw cand list|add|rm、GET/POST /api/cands；名单里的股票总是显示在控制台候选区（标「手工」，复查前显示「待复查」），股市追踪页可输入代码加入 / 移出；取代上一提交的 fw store watch"
git log --oneline -1
cd /home/fox/projects/fate-wheel
git merge --ff-only -q feat/real_time_signal
git log --oneline -1
echo "== test"
.venv/bin/python main.py test 2>&1 | tail -15
