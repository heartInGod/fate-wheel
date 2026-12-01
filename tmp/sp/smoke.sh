#!/bin/bash
cd /home/fox/projects/fate-wheel
P=tmp/venv-new/bin/python
$P main.py monitor check 2>&1 | tail -3
$P main.py monitor once --market > tmp/sp/once.json 2>&1; echo "rc=$?"
$P - <<'EOF'
import json
d = json.load(open("tmp/sp/once.json"))
print("codes", d["codes"], "sampled", d["sampled"], "missing", d["missing"], "errors", d["errors"])
print("indices", {k: (v["price"], v["pct"]) for k, v in d["indices"].items()})
print("market", d.get("market"))
for r in d["stocks"][:6]:
    print(r)
print("no_levels", [r["code"] for r in d["stocks"] if not r["supports"] and not r["resistances"]])
print("no_flow", [r["code"] for r in d["stocks"] if r["main_wan"] is None])
EOF
$P main.py monitor status 2>&1 | head -8
$P main.py monitor eval 2>&1 | head -5
