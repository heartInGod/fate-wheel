#!/bin/bash
cd /home/fox/projects/fate-wheel
.venv/bin/python tmp/sp/probe_sources.py 2>&1 | grep -v "^\s*$" | tail -40
