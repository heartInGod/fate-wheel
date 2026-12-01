#!/bin/bash
set -e
cd /home/fox/projects/fate-wheel
fw store watch add 603078 --name 江化微
fw store watch add 600667 --name 太极实业
echo "== core review"
time fw core review > tmp/sp/core_review.out 2>&1; echo rc=$?
tail -5 tmp/sp/core_review.out
.venv/bin/python - <<'EOF'
import json, sys
sys.path.insert(0, "src")
d = json.load(open("data/derived/core_auto.json", encoding="utf-8"))
st = d.get("stocks") or {}
for c in ("603078", "600667"):
    s = st.get(c) or {}
    print(c, s.get("name"), "screen_ok=", s.get("screen_ok"), s.get("screen_why"), "zone=", s.get("zone"),
          "upside=", s.get("upside_pct"), "industry=", s.get("industry"), s.get("industry_tier"), "policy=", s.get("policy_pts"))
for r in d.get("advice") or []:
    if r["code"] in ("603078", "600667"):
        print("ADVICE", r["code"], r["who"], r["advice"])
EOF
