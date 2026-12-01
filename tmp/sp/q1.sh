cd /home/fox/projects/fate-wheel
grep -n -i "prefect\|deploy\|4200\|worker\|fw-web\|reap" src/fw/__init__.py src/fw/jobs.py src/fw/collectors.py src/fw/common.py src/tests/*.py setup/install.sh setup/validate_flows.sh setup/llm_from_mcode.py config/system.json web/*.js web/*.html src/fw/console.py src/fw/agent/*.py src/fw/llm/*.py src/fw/notify.py
echo ----
ls .venv/lib/python*/site-packages | grep -i -E "apscheduler|fastapi|uvicorn|starlette|tzlocal|httpx|anyio|pydantic|sqlalchemy"
.venv/bin/python --version
which uv
