#!/bin/bash
# 一次性迁移：项目内 data/fw.db → db_path（默认 ~/db/fate-wheel/fw.db），logs/<日期>/ → log_dir（默认 ~/logs/fate-wheel/<日期>/）。
#
# 前提：feat/external-data-dirs 已合并并部署在本目录（config/system.json 里有 log_dir，db_path 已指向新位置）。
# 顺序：检查 → 停后台 → checkpoint 并搬库（前后核对行数）→ 搬日志 → 启动后台 → 打印新位置。
# 盘中（周一至周五 9:15–15:05）或有作业在运行时拒绝执行；--force 跳过这两项检查。
#
# 合并后到执行本脚本之前不要运行 fw 命令：新代码会在新位置自动建一个空库。本脚本会识别空库并挪到 ~/.fate-wheel/trash/，
# 新位置已有数据的库则中止，不覆盖。任何一步失败都会停下并保持后台停止状态，按提示处理后重跑即可（已完成的步骤会跳过）。
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
PY="${FW_PY:-$ROOT/.venv/bin/python}"
FORCE=0
[ "${1:-}" = "--force" ] && FORCE=1
OLD_DB="$ROOT/data/fw.db"
OLD_LOGS="$ROOT/logs"
TRASH="$HOME/.fate-wheel/trash"
TS="$(date +%Y%m%d-%H%M%S)"
say(){ echo "[$(date +%H:%M:%S)] $*"; }
die(){ echo "✗ $*" >&2; exit 1; }

read -r NEW_DB NEW_LOGS < <(PYTHONPATH="$ROOT/src" "$PY" -c '
from fw import common as C
c = C.system_config()
print(C.abspath(c["db_path"]), C.abspath(c["log_dir"]) if c.get("log_dir") else "-")')
[ "$NEW_LOGS" != "-" ] || die "config 里没有 log_dir：本目录的代码还不是 feat/external-data-dirs，先合并再运行"
[ "$NEW_DB" != "$OLD_DB" ] || die "db_path 仍指向 data/fw.db：先合并 feat/external-data-dirs（config/system.json）"
[ "$NEW_LOGS" != "$OLD_LOGS" ] || die "log_dir 仍指向项目内 logs/"
say "库：$OLD_DB → $NEW_DB"
say "日志：$OLD_LOGS/<日期>/ → $NEW_LOGS/<日期>/"

count_rows(){  # 打印 holdings/operations/job_runs 行数，库不存在打印 -
  [ -e "$1" ] || { echo "-"; return; }
  "$PY" - "$1" <<'EOF'
import sqlite3, sys
c = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True)
out = []
for t in ("holdings", "operations", "job_runs"):
    try:
        out.append(f"{t}={c.execute(f'SELECT COUNT(*) FROM {t}').fetchone()[0]}")
    except sqlite3.Error:
        out.append(f"{t}=0")
print(" ".join(out))
EOF
}

# ---- 1. 检查
if [ "$FORCE" = 0 ]; then
  hm=$((10#$(date +%H%M))); dow=$(date +%u)
  if [ "$dow" -le 5 ] && [ "$hm" -ge 915 ] && [ "$hm" -le 1505 ]; then
    die "盘中（9:15–15:05）不迁移：会中断正在运行的时点。收盘后再运行（确需执行加 --force）"
  fi
fi

if [ -e "$OLD_DB" ]; then
  if [ "$FORCE" = 0 ]; then
    busy=$("$PY" - "$OLD_DB" <<'EOF'
import sqlite3, sys
c = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True)
print("、".join(f"{r[0]}({r[1]})" for r in c.execute("SELECT flow, scheduled_at FROM job_runs WHERE status='running'")))
EOF
)
    [ -z "$busy" ] || die "有作业在运行：$busy。等它结束再迁移（确需执行加 --force）"
  fi
  if [ -e "$NEW_DB" ]; then
    rows=$(count_rows "$NEW_DB")
    if [ "$rows" = "holdings=0 operations=0 job_runs=0" ]; then
      mkdir -p "$TRASH"
      for s in "" -wal -shm; do if [ -e "$NEW_DB$s" ]; then mv "$NEW_DB$s" "$TRASH/fw-empty-$TS.db$s"; fi; done
      say "新位置有一个空库（合并后跑过 fw 命令自动建的），已挪到 $TRASH/fw-empty-$TS.db"
    else
      die "新位置已有带数据的库（$rows），不覆盖：$NEW_DB。请人工确认哪个是真源"
    fi
  fi
elif [ -e "$NEW_DB" ]; then
  say "库已在新位置（$(count_rows "$NEW_DB")），跳过搬库"
else
  die "两处都没有库：$OLD_DB、$NEW_DB"
fi

# ---- 2. 停后台
if systemctl is-active --quiet fw-daemon; then
  say "停止 fw-daemon"
  sudo -n systemctl stop fw-daemon
  for _ in $(seq 1 40); do systemctl is-active --quiet fw-daemon || break; sleep 1; done
  systemctl is-active --quiet fw-daemon && die "fw-daemon 40 秒内没有停下"
fi
trap 'echo "✗ 迁移中断，后台保持停止。处理后重跑本脚本；放弃迁移则把文件挪回原处、回退 config/system.json 后 fw start" >&2' ERR

# ---- 3. 搬库
if [ -e "$OLD_DB" ]; then
  "$PY" - "$OLD_DB" <<'EOF'
import sqlite3, sys
c = sqlite3.connect(sys.argv[1])
r = c.execute("PRAGMA quick_check").fetchone()[0]
if r != "ok":
    sys.exit(f"quick_check 失败：{r}")
c.execute("PRAGMA wal_checkpoint(TRUNCATE)")
c.close()
EOF
  before=$(count_rows "$OLD_DB")
  mkdir -p "$(dirname "$NEW_DB")"
  for s in "" -wal -shm; do if [ -e "$OLD_DB$s" ]; then mv "$OLD_DB$s" "$NEW_DB$s"; fi; done
  after=$(count_rows "$NEW_DB")
  [ "$before" = "$after" ] || die "搬库后行数不一致：搬前 $before，搬后 $after"
  say "库已搬到 $NEW_DB（$after）"
fi

# ---- 4. 搬日志（只搬 YYYY-MM-DD 目录；新位置已有同日目录时原目录改名并入，不覆盖、不删除）
mkdir -p "$NEW_LOGS"
moved=0
if [ -d "$OLD_LOGS" ]; then
  for d in "$OLD_LOGS"/*/; do
    [ -d "$d" ] || continue
    name=$(basename "$d")
    [[ "$name" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}$ ]] || continue
    if [ -e "$NEW_LOGS/$name" ]; then
      mv "$d" "$NEW_LOGS/$name/from-project-$TS"
      say "⚠ $NEW_LOGS/$name 已存在，项目内同日日志放到 $name/from-project-$TS/"
    else
      mv "$d" "$NEW_LOGS/"
    fi
    moved=$((moved + 1))
  done
  rmdir "$OLD_LOGS" 2>/dev/null && say "已删除空目录 logs/" || say "⚠ logs/ 里还有非日期内容，没有删除：$(ls -A "$OLD_LOGS" | tr '\n' ' ')"
fi
say "日志目录搬了 $moved 个 → $NEW_LOGS"
trap - ERR

# ---- 5. 启动并核对
"$PY" main.py start
"$PY" main.py store status | head -5
ls -d "$NEW_LOGS/$(date +%F)" >/dev/null 2>&1 && say "今天的日志已写到 $NEW_LOGS/$(date +%F)/" \
  || say "⚠ 还没看到 $NEW_LOGS/$(date +%F)/，过一会用 fw logs path 确认"
say "完成"
