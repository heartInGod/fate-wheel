#!/bin/bash
# P0：项目内 uv 环境（Python 3.12）+ prefect / jsonschema；线上 fw 仍用系统 python3，不受影响
set -e
cd /home/fox/projects/fate-wheel
export PATH="$HOME/.local/bin:$PATH"
echo "== pin"
uv python pin 3.12
echo "== add deps"
uv add "prefect>=3.9,<4" "jsonschema>=4.20,<5" 2>&1 | tail -15
echo "== versions"
.venv/bin/python -V
.venv/bin/python -c "import prefect, jsonschema, fastapi; print('prefect', prefect.__version__, 'jsonschema', jsonschema.__version__, 'fastapi', fastapi.__version__)"
du -sh .venv
ls -la uv.lock
