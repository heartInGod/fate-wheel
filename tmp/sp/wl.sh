cd /home/fox/projects/fate-wheel
.venv/bin/python - <<'EOF'
import sys, json
sys.path.insert(0, "src")
from fw.store import ledger
rows = ledger.watchlist_rows()
print(len(rows))
for r in rows[:3]:
    print(json.dumps(r, ensure_ascii=False)[:300])
print(ledger.norm_code("603078"), ledger.norm_code("600667"))
EOF
curl -s "https://qt.gtimg.cn/q=sh603078,sh600667" | iconv -f gbk -t utf-8 | cut -c1-80
