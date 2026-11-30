"""命令队列与作业开关（fw.db 的 job_commands / job_control），CLI、控制台与 fw-daemon 之间只经这两张表通信。

- 生产方（fw ctl、控制台、premarket_watchdog）：enqueue(job, action, payload) → 命令号；daemon 每秒消费一次。
  action：run（payload: trade_date / slot / force / decide_llm / trigger / 作业参数）、pause、resume。
- pause / resume 同时直接写 job_control：daemon 不在运行也会在下次启动时生效。
- daemon 启动时 recover()：上次进程留下的 running 运行与步骤标记为 crashed（释放重入槽位，替代旧的 fw ctl reap），
  执行中的命令标记失败，太久以前的待执行命令作废（不在重启后突然跑一个早已过时的手动运行）。
- 心跳：daemon 每 30 秒写 meta daemon.heartbeat，命令行据此判断后台是否在线。
"""
from __future__ import annotations

import datetime as dt
import json
import time

from fw import common as C

ACTIONS = ("run", "pause", "resume")
HEARTBEAT_KEY = "daemon.heartbeat"
STALE_PENDING_MIN = 10


def _db():
    from fw.store import db
    return db


def enqueue(job: str, action: str = "run", payload: dict | None = None) -> int:
    from fw.flows.schedule import JOBS
    if job not in JOBS:
        raise ValueError(f"没有这个作业：{job}（可用：{'、'.join(JOBS)}）")
    if action not in ACTIONS:
        raise ValueError(f"不支持的命令：{action}")
    db = _db()
    with db.session() as conn:
        if action in ("pause", "resume"):
            set_paused(conn, job, action == "pause")
        cur = conn.execute("INSERT INTO job_commands(job, action, payload, status, created_at) VALUES (?,?,?,?,?)",
                           (job, action, json.dumps(payload or {}, ensure_ascii=False), "pending", C.iso()))
        return int(cur.lastrowid)


def get(cid: int) -> dict | None:
    db = _db()
    with db.session() as conn:
        r = db.one(conn, "SELECT * FROM job_commands WHERE id=?", (cid,))
    if r:
        r["payload"] = json.loads(r["payload"] or "{}")
        r["result"] = json.loads(r["result"]) if r.get("result") else None
    return r


def wait(cid: int, timeout: float = 30, until=("done", "failed"), interval: float = 0.5) -> dict | None:
    end = time.time() + timeout
    while True:
        r = get(cid)
        if r is None or r["status"] in until or time.time() >= end:
            return r
        time.sleep(interval)


def take_pending() -> list[dict]:
    """取出全部待执行命令并标记为 running（daemon 单进程消费，不会与别人抢）。"""
    db = _db()
    with db.session() as conn:
        rows = db.rows(conn, "SELECT * FROM job_commands WHERE status='pending' ORDER BY id")
        for r in rows:
            conn.execute("UPDATE job_commands SET status='running', started_at=? WHERE id=?", (C.iso(), r["id"]))
            r["payload"] = json.loads(r["payload"] or "{}")
    return rows


def finish(cid: int, status: str, result=None, error: str | None = None):
    db = _db()
    with db.session() as conn:
        conn.execute("UPDATE job_commands SET status=?, finished_at=?, result=?, error=? WHERE id=?",
                     (status, C.iso(), json.dumps(result, ensure_ascii=False, default=str)[:4000] if result is not None else None,
                      (error or None) and error[:1000], cid))


def recent(limit: int = 20) -> list[dict]:
    db = _db()
    with db.session() as conn:
        return db.rows(conn, "SELECT id, job, action, payload, status, created_at, finished_at, error FROM job_commands "
                             "ORDER BY id DESC LIMIT ?", (limit,))


# ---------------------------------------------------------------- 暂停开关

def set_paused(conn, job: str, paused: bool):
    conn.execute("INSERT INTO job_control(job, paused, updated_at) VALUES (?,?,?) "
                 "ON CONFLICT(job) DO UPDATE SET paused=excluded.paused, updated_at=excluded.updated_at",
                 (job, int(paused), C.iso()))


def paused_jobs() -> set[str]:
    db = _db()
    with db.session() as conn:
        return {r["job"] for r in db.rows(conn, "SELECT job FROM job_control WHERE paused=1")}


# ---------------------------------------------------------------- 启动恢复与心跳

def recover() -> dict:
    db = _db()
    now = C.iso()
    cut = (C.now() - dt.timedelta(minutes=STALE_PENDING_MIN)).isoformat(timespec="seconds")
    with db.session() as conn:
        crashed = db.rows(conn, "SELECT run_id, flow FROM job_runs WHERE status='running'")
        conn.execute("UPDATE job_runs SET status='crashed', ended_at=? WHERE status='running'", (now,))
        steps = conn.execute("UPDATE job_steps SET status='crashed', ended_at=?, error='后台重启，运行中断' WHERE status='running'",
                             (now,)).rowcount
        cmds = conn.execute("UPDATE job_commands SET status='failed', finished_at=?, error='后台重启，命令中断' WHERE status='running'",
                            (now,)).rowcount
        expired = conn.execute("UPDATE job_commands SET status='failed', finished_at=?, "
                               "error='后台不在线期间提交，已超过 10 分钟，作废（需要的话重新提交）' "
                               "WHERE status='pending' AND created_at < ?", (now, cut)).rowcount
    return {"crashed_runs": crashed, "crashed_steps": steps, "interrupted_commands": cmds, "expired_commands": expired}


def heartbeat(info: dict | None = None):
    db = _db()
    with db.session() as conn:
        db.set_meta(conn, HEARTBEAT_KEY, {"at": C.iso(), **(info or {})})


def daemon_alive(max_age_s: int = 90) -> tuple[bool, dict | None]:
    db = _db()
    try:
        with db.session() as conn:
            raw = db.get_meta(conn, HEARTBEAT_KEY)
        hb = json.loads(raw) if raw else None
    except Exception:  # noqa: BLE001
        return False, None
    if not hb or not hb.get("at"):
        return False, hb
    age = (C.now() - dt.datetime.fromisoformat(hb["at"])).total_seconds()
    return (age <= max_age_s and not hb.get("stopped")), hb
