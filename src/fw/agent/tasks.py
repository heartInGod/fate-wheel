"""决策任务：上下文包 → 决策循环（模型）→ 校验器 → 落库 → 业务日志 → 通知。

decide() 是 flow 里 decide_premarket / decide_intraday / review_daily / review_weekly 共用的实现。
"""
from __future__ import annotations

import os
import subprocess
import sys

from fw import common as C
from fw.agent import context as CTX
from fw.agent import output as OUT
from fw.agent import render as R
from fw.agent import validator as V
from fw.daily import DailyPack
from fw.llm import config as LC
from fw.llm.client import cost_usd, make_client, Completion
from fw.llm.functions import FunctionRunner
from fw.llm.loop import Limits, run_decision_loop

PROMPT_DIR = os.path.join(C.ROOT, "prompts")
PROMPT_VERSION = "v1"


class LLMNotConfigured(RuntimeError):
    pass


def _prompt(name):
    with open(os.path.join(PROMPT_DIR, f"{name}.{PROMPT_VERSION}.md"), encoding="utf-8") as f:
        return f.read()


def build_system(task, trade_date, slot, runner) -> str:
    sysp = _prompt("system").replace("{{FUNCTIONS}}", runner.catalog() or "（本任务没有可用函数）")
    tp = (_prompt(task) if os.path.exists(os.path.join(PROMPT_DIR, f"{task}.{PROMPT_VERSION}.md")) else "")
    tp = tp.replace("{{TRADE_DATE}}", trade_date).replace("{{SLOT}}", slot or "").replace(
        "{{CONTEXT_NOTE}}", "决策上下文在第一条用户消息里。")
    return sysp + "\n\n" + tp


def transcript_path(trade_date, run_id) -> str:
    return os.path.join(C.ROOT, "logs", C.norm_date(trade_date), "llm", f"{run_id}.json")


def _daily_budget_check(trade_date):
    b = LC.budget()

    def check(_usage):
        from fw.store import db, records
        with db.session() as conn:
            used = records.llm_usage(conn, trade_date)
        if b.get("daily_usd") and used["cost_usd"] and used["cost_usd"] > b["daily_usd"]:
            from fw.llm.loop import BudgetExceeded
            raise BudgetExceeded(f"当日 LLM 费用 {used['cost_usd']} 美元超过上限 {b['daily_usd']}")
    return check


def apply_updates(trade_date, decision_id, thesis_updates, stance_updates) -> list[str]:
    """live 模式：经 thesis.py（thesis_cli）写 thesis.json / 定位；影子模式不执行，只留在决策记录里。"""
    if C.is_shadow():
        return [f"影子期未执行：前提 {len(thesis_updates)} 条、定位 {len(stance_updates)} 条"]
    out = []
    main = os.path.join(C.ROOT, "main.py")
    for u in thesis_updates:
        cmd = [sys.executable, main, "thesis", "check", u["code"], u["premise_id"], "--status", u["status"],
               "--evidence", u["evidence"], "--source", u.get("source") or f"fw:{decision_id}"]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=60, cwd=C.ROOT)
        out.append(f"thesis check {u['code']} {u['premise_id']}: rc={r.returncode}")
    for u in stance_updates:
        cmd = [sys.executable, main, "thesis", "propose", u["code"], "--stance", u["stance"], "--reason", u["reason"],
               "--apply", "--by", "fw"]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=60, cwd=C.ROOT)
        out.append(f"thesis propose/apply {u['code']}: rc={r.returncode}")
    return out


def decide(trade_date, task="premarket", slot=None, *, run_id=None, late=False, client=None, model_ref=None,
           notify=True, research=None) -> dict:
    from fw.store import db, records
    trade_date = C.norm_date(trade_date)
    run_id = run_id or records.new_id(task)
    pack = DailyPack(trade_date, run_id)
    ctx_doc, ctx_md = CTX.load(trade_date, task, slot)
    if not ctx_md:
        raise RuntimeError(f"没有上下文包（{task} {slot or ''}），先运行 build_context")
    tcfg = LC.task_cfg(task)
    mcfg = LC.model_cfg(model_ref or tcfg["model_ref"])
    if client is None:
        ok, msg = LC.ready(model_ref or tcfg["model_ref"])
        if not ok:
            raise LLMNotConfigured(msg)
        client = make_client(mcfg)
    runner = FunctionRunner(task, {"trade_date": trade_date, "slot": slot})
    system = build_system(task, trade_date, slot, runner)
    limits = ctx_doc.get("limits") or {}
    evidence = ctx_doc.get("evidence_index") or []
    thesis_items = (pack.read("compute/thesis_state.json") or {}).get("items") or {}
    did = records.decision_id(task, trade_date, slot)
    with db.session() as conn:
        sent = [a for a in records.premarket_advices(conn, trade_date) if a["decision_id"] != did]
    held = [c for c, v in limits.items() if v.get("held")]

    def validate(decision):
        return V.check(decision, limits, evidence, sent, thesis_items, held)

    b = LC.budget()
    lim = Limits(max_steps=int(tcfg["max_steps"]), max_seconds=int(tcfg["max_seconds"]),
                 per_call_input_tokens=int(b["per_call_input_tokens"]), per_decision_tokens=int(b["per_decision_tokens"]))
    tpath = transcript_path(trade_date, run_id)
    res = run_decision_loop(client=client, system=system, context_md=ctx_md, runner=runner, validate=validate, limits=lim,
                            transcript_path=tpath, budget_check=_daily_budget_check(trade_date),
                            meta={"task": task, "trade_date": trade_date, "slot": slot, "run_id": run_id,
                                  "model": getattr(client, "model", None), "provider": getattr(client, "provider", None),
                                  "prompt_version": PROMPT_VERSION, "context_sha256": C.sha256_text(ctx_md)})
    u = res.usage
    cost = cost_usd(Completion(text="", input_tokens=u["input_tokens"], output_tokens=u["output_tokens"],
                               cache_read_tokens=u["cache_read_tokens"]), LC.pricing())
    llm = {"run_id": run_id, "task": task, "trade_date": trade_date, "provider": getattr(client, "provider", None),
           "model": getattr(client, "model", None), "steps": res.steps, "requests": res.requests,
           "invalid_outputs": res.invalid_outputs, "revisions": res.revisions, "input_tokens": u["input_tokens"],
           "output_tokens": u["output_tokens"], "cache_read_tokens": u["cache_read_tokens"], "cost_usd": cost,
           "latency_ms": u["latency_ms"], "status": res.status, "error": res.error, "transcript_path": C.relpath(tpath)}
    vr = res.validation
    acts = [a for a in (vr.actions if vr else [])]
    for a in acts:  # 模型没写名称时用上限表里的名称（通知/日志可读）
        if not a.get("name") and (limits.get(str(a.get("code"))) or {}).get("name"):
            a["name"] = limits[str(a["code"])]["name"]
    kept = [a for a in acts if a["validation"] != "rejected"]
    degraded = (ctx_doc.get("run") or {}).get("degraded") or []
    with db.session() as conn:
        llm_id = records.save_llm_call(conn, llm)
        records.save_decision(conn, task=task, trade_date=trade_date, slot=slot, run_id=run_id, llm_call_id=llm_id,
                              context_sha256=C.sha256_text(ctx_md), prompt_version=PROMPT_VERSION,
                              payload=res.decision, status=res.status, advices=acts, late_tag=late,
                              degraded=degraded, error=res.error)
    applied = apply_updates(trade_date, did, vr.thesis_updates if vr else [], vr.stance_updates if vr else []) if res.decision else []

    # ---- 通知
    nstatus = None
    if res.decision is None:
        nstatus = OUT.alert(f"{R.TITLE.get(task, task)}无决策", res.error or "模型未给出合格决策", trade_date,
                            R.data_summary(ctx_doc), dedup_key=f"{did}-nodecision") if notify else "未发送（notify=False）"
    else:
        want = (res.decision.get("notify") or {}).get("send", task == "premarket")
        actionable = [a for a in kept if a["action"] in R.ACTIONABLE]
        if task == "intraday" and not actionable:
            want = False
        if notify and want:
            text = R.notify_text(task, trade_date, slot, res.decision, acts, late=late, degraded=degraded,
                                 shadow=C.is_shadow())
            nstatus = OUT.notify("advice" if task in ("premarket", "intraday") else "review", text, did, did)
            if nstatus.startswith(("sent", "shadow")):
                with db.session() as conn:
                    records.mark_advices_sent(conn, did)
        else:
            nstatus = "未发送（无可执行建议）" if task == "intraday" else "未发送（决策要求不发）"
    OUT.append_log(trade_date, R.log_section(task, trade_date, slot, res.decision,
                                             {"actions": acts, "error": res.error,
                                              "thesis_updates": vr.thesis_updates if vr else [],
                                              "stance_updates": vr.stance_updates if vr else [],
                                              "dropped_updates": vr.dropped_updates if vr else []},
                                             late=late, degraded=degraded, llm=llm, notify_status=nstatus,
                                             shadow=C.is_shadow()))
    return {"decision_id": did, "status": res.status, "actions": len(acts),
            "counts": vr.counts if vr else None, "notify": nstatus, "steps": res.steps, "error": res.error,
            "applied": applied, "transcript": C.relpath(tpath)}
