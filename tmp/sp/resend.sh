cd /home/fox/projects/fate-wheel
.venv/bin/python - <<'EOF'
import json, sys
sys.path.insert(0, "src")
from fw.store import db
from fw.agent import render as R, output as OUT
did = "20261201-premarket"
with db.session() as conn:
    d = db.one(conn, "SELECT * FROM decisions WHERE id=?", (did,))
    advs = db.rows(conn, "SELECT * FROM advices WHERE decision_id=? ORDER BY id", (did,))
decision = json.loads(d["payload"])
acts = []
for a in advs:
    acts.append({"code": a["code"], "name": a["name"], "action": a["action"], "qty": a["qty"],
                 "zone": [a["zone_lo"], a["zone_hi"]] if a["zone_lo"] is not None else None,
                 "back_zone": [a["back_lo"], a["back_hi"]] if a["back_lo"] is not None else None,
                 "reason": a["reason"], "validation": a["validation"], "validation_note": a["validation_note"],
                 "flags": json.loads(a["flags"]) if a["flags"] else []})
changes = []
try:
    from fw.pack import DailyPack
except Exception:
    DailyPack = None
try:
    from fw.agent.tasks import DailyPack as DP
    from fw.signals import render as SR
    from fw.store import ledger
    doc = DP("2026-12-01").read("signals/cards_premarket.json")
    held = [h["code"] for h in ledger.holdings_rows(derive=False)]
    changes = SR.changes(doc, held)
except Exception as e:
    print("信号变化读取失败（只发建议）：", e)
degraded = json.loads(d["degraded"]) if d["degraded"] else []
text = R.notify_text("premarket", "2026-12-01", None, decision, acts, changes=changes, degraded=degraded)
text = text.replace("】", "·重跑 09:02】", 1)
print(text)
print("----")
print("通知：", OUT.notify("advice", text, did + "-rerun", did))
EOF
