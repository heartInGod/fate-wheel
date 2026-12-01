"""SQLite 连接与迁移（默认 ~/db/fate-wheel/fw.db，WAL）。

- 路径：config/system.json 的 db_path，环境变量 FW_DB 可覆盖（测试用临时库）。
- 迁移：src/fw/store/migrations/NNN_*.sql 按序执行，schema_migrations 记录已执行版本；
  connect() 时自动检查（后台作业、控制台接口、命令行都会经过这里）。
"""
from __future__ import annotations

import contextlib
import glob
import os
import sqlite3

from fw import common as C

MIGRATIONS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "migrations")


def db_path() -> str:
    return os.environ.get("FW_DB") or C.abspath(C.system_config()["db_path"])


def _migrate(conn: sqlite3.Connection) -> list[str]:
    conn.execute("CREATE TABLE IF NOT EXISTS schema_migrations (version TEXT PRIMARY KEY, applied_at TEXT NOT NULL)")
    done = {r[0] for r in conn.execute("SELECT version FROM schema_migrations")}
    applied = []
    for path in sorted(glob.glob(os.path.join(MIGRATIONS_DIR, "*.sql"))):
        ver = os.path.basename(path).split("_", 1)[0]
        if ver in done:
            continue
        with open(path, encoding="utf-8") as f:
            sql = f.read()
        conn.executescript(sql)  # 迁移语句都写成 IF NOT EXISTS，中途失败可重复执行
        with conn:
            conn.execute("INSERT INTO schema_migrations(version, applied_at) VALUES (?, ?)", (ver, C.iso()))
        applied.append(ver)
    return applied


def connect(path: str | None = None, migrate: bool = True) -> sqlite3.Connection:
    path = path or db_path()
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    conn = sqlite3.connect(path, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=5000")
    if migrate:
        _migrate(conn)
    return conn


@contextlib.contextmanager
def session(path: str | None = None):
    """with session() as conn: ...  —— 正常退出提交，异常回滚，最后关闭。"""
    conn = connect(path)
    try:
        yield conn
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()


def rows(conn, sql, args=()) -> list[dict]:
    return [dict(r) for r in conn.execute(sql, args)]


def one(conn, sql, args=()) -> dict | None:
    r = conn.execute(sql, args).fetchone()
    return dict(r) if r else None


def set_meta(conn, key, value):
    conn.execute("INSERT INTO meta(key, value, updated_at) VALUES (?, ?, ?) "
                 "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                 (key, value if isinstance(value, str) else C.dumps(value, None), C.iso()))


def get_meta(conn, key, default=None):
    r = one(conn, "SELECT value FROM meta WHERE key=?", (key,))
    return r["value"] if r else default


def backup(dest: str, path: str | None = None) -> str:
    """在线备份（sqlite3 backup API），写入期间也安全。"""
    os.makedirs(os.path.dirname(os.path.abspath(dest)), exist_ok=True)
    src = connect(path, migrate=False)
    try:
        dst = sqlite3.connect(dest)
        with dst:
            src.backup(dst)
        dst.close()
    finally:
        src.close()
    return dest
