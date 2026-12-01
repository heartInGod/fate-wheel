#!/bin/bash
cd /home/fox/projects/fate-wheel
sed -n '/dependencies/,/]/p' pyproject.toml
command -v uv; uv --version 2>&1
.venv/bin/python -c "import prefect, sys; print('venv prefect', prefect.__version__, sys.version)" 2>&1 | tail -1
systemctl is-active fw-prefect-worker fw-prefect-server fw-web fw-daemon
grep -n ExecStart /etc/systemd/system/fw-prefect-worker.service 2>/dev/null
