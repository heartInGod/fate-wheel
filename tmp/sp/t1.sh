#!/bin/bash
cd /home/fox/projects/fate-wheel
python3 setup/gen_schemas.py 2>&1 | tail -2
git status --short schemas
.venv/bin/python -m unittest src.tests.test_fw_monitor 2>&1 | tail -40
