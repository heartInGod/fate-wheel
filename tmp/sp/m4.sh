cd /home/fox/projects/fate-wheel
.venv/bin/python - <<'EOF'
import json, glob, os, collections
d = "data/daily/2026-11-30/signals"
files = sorted(glob.glob(f"{d}/cards_*.json"))
print("files:", [os.path.basename(f) for f in files])
held = None
tot = collections.Counter(); comp_tot = collections.Counter()
for f in files:
    doc = json.load(open(f))
    data = doc.get("data", doc)
    tag = os.path.basename(f)[6:-5]
    cards = list(data.get("market") or [])
    for code, v in (data.get("securities") or {}).items():
        cards += v
    ch = [c for c in cards if c.get("change")]
    comp = collections.Counter(c.get("compression") for c in cards)
    held = {c for c, m in (data.get("meta") or {}).items() if (m or {}).get("held")}
    chh = [c for c in ch if not c.get("code") or c.get("code") in held]
    for c in ch: tot[c["lens"]] += 1
    comp_tot.update(comp)
    print(f"{tag}: cards {len(cards)} {dict(comp)} | change {len(ch)} (大盘+持仓 {len(chh)}): " +
          "; ".join(f"{c['lens']}{'@'+c['code'] if c.get('code') else ''}:{c['change']}" for c in ch)[:400])
print("change by lens:", dict(tot))
print("compression total:", dict(comp_tot))
EOF
echo ---- notifications sent today by slot
.venv/bin/python - <<'EOF'
import sqlite3
c = sqlite3.connect("file:data/fw.db?mode=ro", uri=True)
for r in c.execute("select substr(sent_at,12,5), kind, status, dedup_key from notifications where sent_at like '2026-11-30%' order by id"): print(r)
EOF
echo ---- lenses: data sources of intraday signals
git show origin/main:src/fw/signals/lenses.py | grep -n "^def \|intraday\|realtime\|snap\[" | head -60
