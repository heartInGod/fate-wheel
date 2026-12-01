#!/bin/bash
# 一次性修复：后台在迁移前就用新代码重启了，在 ~/db/fate-wheel/fw.db 建了空库。
# 停后台 → 把新库里 09:35 的决策相关行合并回 data/fw.db → 新库挪 trash → migrate_data_dirs.sh --force
set -euo pipefail
cd ~/projects/fate-wheel
PY=.venv/bin/python
NEW_DB="$HOME/db/fate-wheel/fw.db"
TRASH="$HOME/.fate-wheel/trash"
TS="$(date +%Y%m%d-%H%M%S)"

echo "[$(date +%T)] 停止 fw-daemon"
sudo -n systemctl stop fw-daemon
for _ in $(seq 1 40); do systemctl is-active --quiet fw-daemon || break; sleep 1; done
systemctl is-active --quiet fw-daemon && { echo "✗ 后台没停下"; exit 1; }

echo "[$(date +%T)] 合并新库 → data/fw.db"
"$PY" - "$NEW_DB" data/fw.db <<'EOF'
import sqlite3, sys
src = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True)
dst = sqlite3.connect(sys.argv[2])
for t in ("llm_calls", "decisions", "advices", "notifications"):
    info = list(src.execute(f"PRAGMA table_info([{t}])"))
    dcols = {r[1] for r in dst.execute(f"PRAGMA table_info([{t}])")}
    pks = [r for r in info if r[5]]
    skip = {pks[0][1]} if len(pks) == 1 and pks[0][2].upper() == "INTEGER" else set()
    cols = [r[1] for r in info if r[1] not in skip and r[1] in dcols]
    ql = ",".join(f"[{c}]" for c in cols)
    before = dst.execute(f"SELECT COUNT(*) FROM [{t}]").fetchone()[0]
    rows = src.execute(f"SELECT {ql} FROM [{t}]").fetchall()
    dst.executemany(f"INSERT OR IGNORE INTO [{t}] ({ql}) VALUES ({','.join('?'*len(cols))})", rows)
    after = dst.execute(f"SELECT COUNT(*) FROM [{t}]").fetchone()[0]
    print(f"  {t}: 新库 {len(rows)} 行，旧库 {before} → {after}")
dst.commit()
dst.close()
EOF

mkdir -p "$TRASH"
for s in "" -wal -shm; do if [ -e "$NEW_DB$s" ]; then mv "$NEW_DB$s" "$TRASH/fw-premigrate-$TS.db$s"; fi; done
echo "[$(date +%T)] 新库已挪到 $TRASH/fw-premigrate-$TS.db"

bash setup/migrate_data_dirs.sh --force
