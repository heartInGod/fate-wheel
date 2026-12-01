#!/bin/bash
cd /home/fox/projects/fate-wheel
echo "== test"
.venv/bin/python main.py test 2>&1 | tail -3
echo "== restart $(date +%H:%M:%S)"
fw start 2>&1 | tail -5
sleep 6
systemctl is-active fw-daemon
curl -s http://127.0.0.1:8765/api/health; echo
echo "== cands"
curl -s http://127.0.0.1:8765/api/cands; echo
curl -s -o /dev/null -w "POST without header: %{http_code}\n" -X POST -H 'Content-Type: application/json' -d '{"codes":["600000"]}' http://127.0.0.1:8765/api/cands
echo "== status"
fw ctl status 2>&1 | grep -A3 -E '"running"|"commands"' | head -12
fw ctl status 2>&1 | grep -B1 -A6 '"flow"' | head -30
echo "== llm"
.venv/bin/python setup/llm_ping.py 2>&1 | tail -5
date +%H:%M:%S
