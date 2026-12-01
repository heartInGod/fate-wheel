"""业务记录 DAO：决策与建议、运行镜像、数据集、LLM 调用、通知、检索。"""
from __future__ import annotations

import json
import uuid

from fw import common as C
from fw.store import db


def new_id(prefix: str) -> str:
    return f"{prefix}-{C.now().strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:6]}"


# ---------------------------------------------------------------- 决策与建议

def decision_id(task: str, trade_date: str, slot: str | None) -> str:
    return f"{C.compact_date(trade_date)}-{task}" + (f"-{slot.replace(':', '')}" if slot else "")


def save_decision(conn, *, task, trade_date, slot, run_id, llm_call_id, context_sha256, prompt_version,
                  payload, status, advices, late_tag=False, degraded=None, error=None) -> str:
    """同一 (task, trade_date, slot) 只保留最新一份（重跑覆盖，旧建议一并替换）。"""
    did = decision_id(task, trade_date, slot)
    conn.execute("DELETE FROM advices WHERE decision_id=?", (did,))
    conn.execute("DELETE FROM decisions WHERE id=?", (did,))
    conn.execute("INSERT INTO decisions(id, task, trade_date, slot, run_id, llm_call_id, context_sha256, prompt_version, "
                 "payload, status, late_tag, degraded, error, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                 (did, task, trade_date, slot, run_id, llm_call_id, context_sha256, prompt_version,
                  C.dumps(payload, None) if payload is not None else None, status, int(bool(late_tag)),
                  C.dumps(degraded, None) if degraded else None, error, C.iso()))
    for i, a in enumerate(advices or []):
        zone, back = a.get("zone") or [None, None], a.get("back_zone") or [None, None]
        conn.execute("INSERT INTO advices(id, decision_id, trade_date, code, name, action, sleeve, qty, zone_lo, zone_hi, "
                     "back_lo, back_hi, valid_until, confidence, vs_system, override_reason, reason, evidence, validation, "
                     "validation_note, flags, qty_before_clip) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                     (f"{did}-{i + 1:02d}-{a.get('code')}", did, trade_date, a.get("code"), a.get("name"), a.get("action"),
                      a.get("sleeve"), a.get("qty"), zone[0], zone[1], back[0], back[1], a.get("valid_until"),
                      a.get("confidence"), a.get("vs_system"), a.get("override_reason"), a.get("reason"),
                      C.dumps(a.get("evidence") or [], None), a.get("validation", "pass"), a.get("validation_note"),
                      C.dumps(a.get("flags") or [], None), a.get("qty_before_clip")))
    return did


def mark_advices_sent(conn, decision_id_: str, skip=()):
    """把该决策推送出去的建议标 sent=1；skip 里的 (code, action)（已读、未随通知发送）不标。"""
    skip = {(str(c), a) for c, a in skip}
    for r in db.rows(conn, "SELECT id, code, action FROM advices WHERE decision_id=? AND validation!='rejected'", (decision_id_,)):
        if (str(r["code"]), r["action"]) not in skip:
            conn.execute("UPDATE advices SET sent=1 WHERE id=?", (r["id"],))


ADVICE_ACTIONABLE = ("buy", "sell", "t_pair")


def today_advices(conn, trade_date: str) -> list[dict]:
    """当天盘前 / 盘中的可操作个股建议（买入 / 卖出 / 做T，qty>0，未被拒绝），带决策的 task / slot / created_at。"""
    out = db.rows(conn, "SELECT a.*, d.task, d.slot, d.created_at FROM advices a JOIN decisions d ON d.id=a.decision_id "
                        "WHERE d.trade_date=? AND d.task IN ('premarket','intraday') AND a.validation!='rejected' "
                        "AND a.action IN ('buy','sell','t_pair') AND COALESCE(a.qty,0)>0", (trade_date,))
    for a in out:
        for k in ("evidence", "flags"):
            a[k] = json.loads(a[k]) if a.get(k) else []
    return out


def advice_read_keys(conn, trade_date: str) -> set[tuple[str, str]]:
    """当天已读的 {(code, action)}。"""
    return {(str(r["code"]), r["action"]) for r in
            db.rows(conn, "SELECT code, action FROM advice_reads WHERE trade_date=?", (trade_date,))}


def set_advice_read(conn, trade_date: str, code: str, action: str, read: bool = True, by: str = "console"):
    if read:
        conn.execute("INSERT INTO advice_reads(trade_date, code, action, read_at, by) VALUES (?,?,?,?,?) "
                     "ON CONFLICT(trade_date, code, action) DO NOTHING", (trade_date, str(code), action, C.iso(), by))
    else:
        conn.execute("DELETE FROM advice_reads WHERE trade_date=? AND code=? AND action=?", (trade_date, str(code), action))


def decisions_on(conn, trade_date: str, task: str | None = None) -> list[dict]:
    sql, args = "SELECT * FROM decisions WHERE trade_date=?", [trade_date]
    if task:
        sql += " AND task=?"
        args.append(task)
    out = db.rows(conn, sql + " ORDER BY created_at", args)
    for d in out:
        d["payload"] = json.loads(d["payload"]) if d.get("payload") else None
        d["advices"] = advices_of(conn, d["id"])
    return out


def advices_of(conn, did: str) -> list[dict]:
    out = db.rows(conn, "SELECT * FROM advices WHERE decision_id=? ORDER BY id", (did,))
    for a in out:
        for k in ("evidence", "flags"):
            a[k] = json.loads(a[k]) if a.get(k) else []
    return out


def advice_history(conn, code: str, since: str) -> list[dict]:
    return db.rows(conn, "SELECT a.*, d.task, d.slot FROM advices a JOIN decisions d ON d.id=a.decision_id "
                         "WHERE a.code=? AND a.trade_date>=? ORDER BY a.trade_date, a.id", (code, since))


def premarket_advices(conn, trade_date: str) -> list[dict]:
    """当天已发（通过/裁剪）的建议：盘中 flow 用来判断方向冲突。"""
    return db.rows(conn, "SELECT a.* FROM advices a JOIN decisions d ON d.id=a.decision_id WHERE d.trade_date=? "
                         "AND a.validation!='rejected' ORDER BY a.id", (trade_date,))


# ---------------------------------------------------------------- 运行镜像

def run_start(conn, run_id, flow, trade_date, scheduled_at=None, deployment=None, late_tag=False, trigger=None):
    """同一 run_id 再次开始（重启后补跑）只刷新开始时间与状态，保留 phase，供盘前只补跑决策阶段。"""
    conn.execute("INSERT INTO job_runs(run_id, flow, deployment, trade_date, scheduled_at, started_at, status, late_tag, trigger) "
                 "VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(run_id) DO UPDATE SET started_at=excluded.started_at, status='running', "
                 "ended_at=NULL, trigger=excluded.trigger, late_tag=excluded.late_tag",
                 (run_id, flow, deployment, trade_date, scheduled_at, C.iso(), "running", int(bool(late_tag)), trigger))


def run_phase(conn, run_id, phase: str | None = None) -> str | None:
    """读（phase=None）或写运行阶段。"""
    if phase is not None:
        conn.execute("UPDATE job_runs SET phase=? WHERE run_id=?", (phase, run_id))
        return phase
    r = db.one(conn, "SELECT phase FROM job_runs WHERE run_id=?", (run_id,))
    return r["phase"] if r else None


def run_end(conn, run_id, status, summary=None, degraded=None):
    conn.execute("UPDATE job_runs SET ended_at=?, status=?, summary=?, degraded=? WHERE run_id=?",
                 (C.iso(), status, C.dumps(summary, None) if summary is not None else None,
                  C.dumps(degraded, None) if degraded else None, run_id))


def runs_on(conn, trade_date: str, flow: str | None = None) -> list[dict]:
    sql, args = "SELECT * FROM job_runs WHERE trade_date=?", [trade_date]
    if flow:
        sql += " AND flow=?"
        args.append(flow)
    return db.rows(conn, sql + " ORDER BY started_at", args)


# ---------------------------------------------------------------- 数据集（manifest 镜像）

def upsert_dataset(conn, trade_date, entry: dict, run_id=None):
    conn.execute("INSERT INTO datasets(trade_date, name, path, schema_id, schema_version, as_of, generated_at, sha256, status, "
                 "error_count, critical, run_id) VALUES (?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(trade_date, name) DO UPDATE SET "
                 "path=excluded.path, schema_id=excluded.schema_id, schema_version=excluded.schema_version, as_of=excluded.as_of, "
                 "generated_at=excluded.generated_at, sha256=excluded.sha256, status=excluded.status, "
                 "error_count=excluded.error_count, critical=excluded.critical, run_id=excluded.run_id",
                 (trade_date, entry["name"], entry.get("path"), entry.get("schema"), entry.get("schema_version"),
                  entry.get("as_of"), entry.get("generated_at"), entry.get("sha256"), entry.get("status"),
                  entry.get("error_count"), int(bool(entry.get("critical"))), run_id))


# ---------------------------------------------------------------- LLM 调用

def save_llm_call(conn, rec: dict) -> str:
    rec = dict(rec)
    rec.setdefault("id", new_id("llm"))
    rec.setdefault("created_at", C.iso())
    cols = ["id", "run_id", "task", "trade_date", "provider", "model", "steps", "requests", "invalid_outputs", "revisions",
            "input_tokens", "output_tokens", "cache_read_tokens", "cost_usd", "latency_ms", "status", "error",
            "transcript_path", "created_at", "stage"]
    conn.execute(f"INSERT OR REPLACE INTO llm_calls({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
                 tuple(rec.get(c) for c in cols))
    return rec["id"]


def llm_usage(conn, trade_date: str) -> dict:
    r = db.one(conn, "SELECT COUNT(*) n, SUM(input_tokens) i, SUM(output_tokens) o, SUM(cache_read_tokens) c, "
                     "SUM(cost_usd) usd, SUM(latency_ms) ms FROM llm_calls WHERE trade_date=?", (trade_date,))
    return {"calls": r["n"], "input_tokens": r["i"] or 0, "output_tokens": r["o"] or 0,
            "cache_read_tokens": r["c"] or 0, "cost_usd": round(r["usd"] or 0, 4), "latency_ms": r["ms"] or 0}


# ---------------------------------------------------------------- 通知

def notification_sent(conn, dedup_key: str) -> bool:
    r = db.one(conn, "SELECT status FROM notifications WHERE dedup_key=?", (dedup_key,))
    return bool(r and r["status"] in ("sent", "shadow"))


def save_notification(conn, *, channel, kind, dedup_key, body, status, error=None, decision_id_=None):
    conn.execute("INSERT INTO notifications(channel, kind, decision_id, dedup_key, body_sha256, body, status, error, sent_at) "
                 "VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(dedup_key) DO UPDATE SET status=excluded.status, "
                 "error=excluded.error, sent_at=excluded.sent_at, body=excluded.body, body_sha256=excluded.body_sha256",
                 (channel, kind, decision_id_, dedup_key, C.sha256_text(body), body, status, error, C.iso()))


# ---------------------------------------------------------------- 检索

def save_research(conn, rec: dict):
    cols = ["id", "trade_date", "kind", "question", "status", "path", "sources_ok", "sources_bad", "tools_json",
            "tokens", "error", "created_at"]
    rec = dict(rec)
    rec.setdefault("created_at", C.iso())
    conn.execute(f"INSERT OR REPLACE INTO research_items({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
                 tuple(rec.get(c) for c in cols))
