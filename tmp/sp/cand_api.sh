#!/bin/bash
H='X-FW-Console: 1'
U=http://127.0.0.1:8765/api/cands
curl -s -X POST -H "$H" -H 'Content-Type: application/json' -d '{"codes":["600000"]}' $U; echo
curl -s -X POST -H "$H" -H 'Content-Type: application/json' -d '{"codes":["600000"]}' $U/remove; echo
curl -s -X POST -H "$H" -H 'Content-Type: application/json' -d '{"codes":["159813"]}' $U; echo
curl -s $U | python3 -c 'import json,sys; print([w["code"] for w in json.load(sys.stdin)])'
