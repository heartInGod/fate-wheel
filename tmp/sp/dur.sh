#!/bin/bash
cd /home/fox/projects/fate-wheel
.venv/bin/python tmp/sp/durations.py 2>&1 | tail -5
