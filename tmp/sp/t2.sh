#!/bin/bash
cd /home/fox/projects/fate-wheel
export UV_PROJECT_ENVIRONMENT=/home/fox/projects/fate-wheel/tmp/venv-new
uv sync --frozen 2>&1 | tail -3
tmp/venv-new/bin/python -m unittest src.tests.test_fw_monitor 2>&1 | grep -vE "^\s*$" | tail -40
