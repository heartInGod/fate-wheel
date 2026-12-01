#!/bin/bash
cd ~/projects/fate-wheel
export PATH="$HOME/.local/bin:$PATH"
fw ctl status 2>&1 | head -30
echo ---
grep -n '/api/' src/fw/webapp.py | grep -iE 'hold|overview|portfolio|account' | head
echo ---
for p in /api/overview /api/holdings; do
  echo "== $p"; curl -s -m 10 "http://127.0.0.1:8765$p" | head -c 600; echo
done
