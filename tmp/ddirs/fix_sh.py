#!/usr/bin/env python3
import os
p = os.path.expanduser("~/projects/fate-wheel-ddirs/setup/migrate_data_dirs.sh")
t = open(p, encoding="utf-8").read()
pairs = [
    ('for s in "" -wal -shm; do [ -e "$NEW_DB$s" ] && mv "$NEW_DB$s" "$TRASH/fw-empty-$TS.db$s"; done',
     'for s in "" -wal -shm; do if [ -e "$NEW_DB$s" ]; then mv "$NEW_DB$s" "$TRASH/fw-empty-$TS.db$s"; fi; done'),
    ('for s in "" -wal -shm; do [ -e "$OLD_DB$s" ] && mv "$OLD_DB$s" "$NEW_DB$s"; done',
     'for s in "" -wal -shm; do if [ -e "$OLD_DB$s" ]; then mv "$OLD_DB$s" "$NEW_DB$s"; fi; done'),
    ('PY="$ROOT/.venv/bin/python"', 'PY="${FW_PY:-$ROOT/.venv/bin/python}"'),
]
for a, b in pairs:
    assert t.count(a) == 1, a
    t = t.replace(a, b)
open(p, "w", encoding="utf-8").write(t)
os.chmod(p, 0o755)
print("ok")
