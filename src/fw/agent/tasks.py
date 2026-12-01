"""决策任务：上下文包 → 决策循环（模型）→ 校验器 → 落库 → 业务日志 → 通知。

盘前 / 盘中（v0.2 分步）：
  1. verdict：全部持仓 + 观察池 + 长线候选分批（默认每批 1 只，并行），每批输入 = 共享大盘块 + 账户块 + 该批逐股块 + 硬约束；
     模型可 request 下钻、analyze 单 lens 深入分析，最后给出 stock_verdict（每只一条）；预校验被拒的给一次修订。
  2. 系统把全部 verdict 拼成草稿 decision，原样跑 validator.check()（跨股约束在这里统一校验）。
  3. decision：模型看到草稿 + 校验结果 + 账户 / 两仓额度 / 附加信息，提交最终完整 decision（可修改），再校验落库。
     聚合阶段失败时用草稿（status=partial），不丢逐股结论。
复盘 / 周报：单段决策（上下文见 fw.jobs.build_review_context）。
通知：盘前 / 盘中只在有操作建议或信号变化时发；控制台已读的建议（同交易日同股同动作，fw.advices）不重复推送。
"""
from __future__ import annotations

import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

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
STAGED = ("premarket", "intraday")
ACTION_KEYS = ("code", "name", "action", "sleeve", "qty", "zone", "back_zone", "valid_until", "confidence", "reason", "evidence",
               "vs_system", "override_reason", "tranche", "plan_flags")


class LLMNotConfigured(RuntimeError):
    pass


def _prompt(name):
    with open(os.path.join(PROMPT_DIR, f"{name}.{PROMPT_VERSION}.md"), encoding="utf-8") as f:
        return f.read()


def build_system(task, trade_date, slot, runner, stage=None) -> str:
    sysp = _prompt("system").replace("{{FUNCTIONS}}", runner.catalog() or "（本任务没有可用函数）")
    name = stage or task
    tp = (_prompt(name) if os.path.exists(os.path.join(PROMPT_DIR, f"{name}.{PROMPT_VERSION}.md")) else "")
    tp = tp.replace("{{TRADE_DATE}}", trade_date).replace("{{SLOT}}", slot or "").replace("{{TASK}}", task).replace(
        "{{CONTEXT_NOTE}}", "决策上下文在第一条用户消息里。")
    return sysp + "\n\n" + tp


def transcript_path(trade_date, run_id, suffix="") -> str:
    from fw.util import logroll
    return os.path.join(logroll.SYS_LOGS, C.norm_date(trade_date), "llm", f"{run_id}{suffix}.json")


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
    """live 模式：经 thesis_cli 写 thesis.json / 定位；影子模式不执行，只留在决策记录里。"""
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


def _client(model_ref, client):
    tcfg_ref = model_ref or "default"
    if client is not None:
        return client, (lambda: client)
    ok, msg = LC.ready(tcfg_ref)
    if not ok:
        raise LLMNotConfigured(msg)
    mcfg = LC.model_cfg(tcfg_ref)
    return make_client(mcfg), (lambda: make_client(mcfg))


def _limits(tcfg, steps=None, seconds=None, revisions=3):
    b = LC.budget()
    return Limits(max_steps=int(steps or tcfg["max_steps"]), max_seconds=int(seconds or tcfg["max_seconds"]),
                  per_call_input_tokens=int(b["per_call_input_tokens"]), per_decision_tokens=int(b["per_decision_tokens"]),
                  max_revisions=revisions)


def _llm_rec(run_id, task, trade_date, client, res_or_usage, stage, tpath=None, status=None, error=None):
    u = res_or_usage.usage if hasattr(res_or_usage, "usage") else res_or_usage
    cost = cost_usd(Completion(text="", input_tokens=u["input_tokens"], output_tokens=u["output_tokens"],
                               cache_read_tokens=u["cache_read_tokens"]), LC.pricing())
    r = res_or_usage if hasattr(res_or_usage, "usage") else None
    return {"run_id": run_id, "task": task, "trade_date": trade_date, "provider": getattr(client, "provider", None),
            "model": getattr(client, "model", None), "steps": r.steps if r else u.get("calls"), "requests": r.requests if r else 0,
            "invalid_outputs": r.invalid_outputs if r else 0, "revisions": r.revisions if r else 0,
            "input_tokens": u["input_tokens"], "output_tokens": u["output_tokens"], "cache_read_tokens": u["cache_read_tokens"],
            "cost_usd": cost, "latency_ms": u["latency_ms"], "status": status or (r.status if r else "ok"),
            "error": error if error is not None else (r.error if r else None), "transcript_path": C.relpath(tpath) if tpath else None,
            "stage": stage}


def _as_action(v: dict) -> dict:
    return {k: v[k] for k in ACTION_KEYS if k in v and v[k] is not None}


# ================================================================ 逐股 verdict

def _verdict_validator(codes, limits, evidence, sent, held):
    def validate(turn):
        got = [str(v["code"]) for v in turn.get("verdicts") or []]
        extra = [c for c in got if c not in codes]
        miss = [c for c in codes if c not in got]
        dup = sorted({c for c in got if got.count(c) > 1})
        res = V.check({"actions": [_as_action(v) for v in turn["verdicts"] if str(v["code"]) in codes]}, limits, evidence, sent,
                      None, held)
        fb = list(res.feedback)
        if extra:
            fb.append(f"不属于本批的标的：{'、'.join(extra)}（只给本批标的写结论）")
        if miss:
            fb.append(f"缺少结论：{'、'.join(miss)}（本批每只都要一条）")
        if dup:
            fb.append(f"同一标的多条结论：{'、'.join(dup)}（每只只写一条）")
        res.feedback = fb
        res.accepted = not fb
        return res
    return validate


def _run_verdicts(task, trade_date, slot, run_id, ctx_doc, client_factory, tcfg, analyzer, sent, notify_budget):
    blocks = ctx_doc["blocks"]
    stocks, order = blocks["stocks"], blocks["order"]
    limits = ctx_doc.get("limits") or {}
    held = [c for c, v in limits.items() if v.get("held")]
    bsize = max(1, int(tcfg.get("verdict_batch", 1)))
    conc = max(1, int(tcfg.get("verdict_concurrency", 4)))
    batches = [order[i:i + bsize] for i in range(0, len(order), bsize)]
    shared = blocks["market_md"] + "\n" + blocks["account_md"] + "\n"

    def one(ib):
        i, codes = ib
        client = client_factory()
        runner = FunctionRunner(task, {"trade_date": trade_date, "slot": slot})
        system = build_system(task, trade_date, slot, runner, stage="verdict")
        md = (shared + f"## 本批标的（{len(codes)} 只：{'、'.join(codes)}）\n\n" + "\n".join(stocks[c]["md"] for c in codes)
              + "\n" + blocks["constraints_md"])
        ev = set(ctx_doc.get("evidence_index") or [])

        def validate(turn):
            return _verdict_validator(codes, limits, ev | analyzer.keys, sent, held)(turn)
        tpath = transcript_path(trade_date, run_id, f"-v{i + 1:02d}")
        res = run_decision_loop(client=client, system=system, context_md=md, runner=runner, validate=validate,
                                limits=_limits(tcfg, tcfg.get("verdict_max_steps", 8), tcfg.get("verdict_max_seconds", 300), 1),
                                transcript_path=tpath, budget_check=notify_budget, terminal=("verdict",), on_analyze=analyzer,
                                meta={"task": task, "stage": "verdict", "batch": codes, "trade_date": trade_date, "slot": slot,
                                      "run_id": run_id, "model": getattr(client, "model", None), "prompt_version": PROMPT_VERSION,
                                      "context_sha256": C.sha256_text(md)})
        return codes, res, client, tpath

    if conc == 1 or len(batches) == 1:
        outs = [one(x) for x in enumerate(batches)]
    else:
        with ThreadPoolExecutor(max_workers=min(conc, len(batches))) as ex:
            outs = list(ex.map(one, enumerate(batches)))
    return outs


def _aggregate_md(ctx_doc, verdicts, missing, draft_vr, thesis_u, stance_u, analyzer) -> str:
    b = ctx_doc["blocks"]
    L = [b["market_md"], b["account_md"], "## 逐股结论（第一阶段，系统已按硬约束预校验）"]
    for a in draft_vr.actions:
        v = verdicts.get(str(a["code"])) or {}
        mark = {"pass": "通过", "clipped": "裁剪", "rejected": "拒绝"}[a["validation"]]
        L.append(f"- {a.get('name') or (b['stocks'].get(str(a['code'])) or {}).get('name') or ''} {a['code']}"
                 f"（{(b['stocks'].get(str(a['code'])) or {}).get('role', '-')}）：{a['action']} {a.get('qty') or 0}"
                 + (f" 区间 {a.get('zone')}" if a.get("zone") else "") + (f" 回补 {a.get('back_zone')}" if a.get("back_zone") else "")
                 + f" sleeve={a.get('sleeve') or '-'} 置信 {a.get('confidence')} vs_system={a.get('vs_system')}"
                 + (f" 批次 {a['tranche']}" if a.get("tranche") else "") + (f" 标记 {a['plan_flags']}" if a.get("plan_flags") else "")
                 + f"｜{mark}" + (f"：{a['validation_note']}" if a.get("validation_note") else ""))
        L.append(f"  - 理由：{a.get('reason')}｜证据：{'、'.join(a.get('evidence') or [])}"
                 + (f"｜override：{a['override_reason']}" if a.get("override_reason") else ""))
        if v.get("analysis"):
            L.append(f"  - 分析：{v['analysis']}")
    if missing:
        L.append(f"- ⚠ 逐股阶段未给出结论：{'、'.join(missing)}（模型调用失败；这些标的的完整信息见下方）")
        for c in missing:
            L.append(b["stocks"][c]["md"])
    if analyzer.results:
        L.append("## 分析器结论（analyze）")
        L += [f"- [{r['key']}] {r['conclusion']}（{r.get('direction')}，{r.get('confidence')}）" for r in analyzer.results]
    if thesis_u or stance_u:
        L.append("## 逐股阶段提出的前提核实 / 定位调整（草稿）")
        L += [f"- thesis {u['code']} {u['premise_id']} → {u['status']}：{u['evidence']}" for u in thesis_u]
        L += [f"- stance {u['code']} → {u['stance']}：{u['reason']}" for u in stance_u]
    L.append(b.get("extras_md") or "")
    L.append(b["constraints_md"])
    return "\n".join(x.rstrip("\n") for x in L if x is not None) + "\n"


# ================================================================ 入口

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
    client, factory = _client(model_ref or tcfg["model_ref"], client)
    limits = ctx_doc.get("limits") or {}
    evidence = set(ctx_doc.get("evidence_index") or [])
    thesis_items = (pack.read("compute/thesis_state.json") or {}).get("items") or {}
    did = records.decision_id(task, trade_date, slot)
    with db.session() as conn:
        sent = [a for a in records.premarket_advices(conn, trade_date) if a["decision_id"] != did]
    held = [c for c, v in limits.items() if v.get("held")]
    budget = _daily_budget_check(trade_date)
    llm_rows, stages = [], {}
    staged = task in STAGED and (ctx_doc.get("blocks") or {}).get("stocks") is not None
    verdicts, draft = {}, None

    if staged:
        from fw.agent.analyzers import Analyzer
        tag = "premarket" if task != "intraday" else (slot or "").replace(":", "")
        cards = pack.read(f"signals/cards_{tag}.json") or {}
        an = Analyzer(factory(), trade_date, cards, int(tcfg.get("analyze_max", 6)))
        if client is not None and factory() is client:    # 测试注入的客户端：串行
            tcfg = {**tcfg, "verdict_concurrency": 1}
        outs = _run_verdicts(task, trade_date, slot, run_id, ctx_doc, factory, tcfg, an, sent, budget)
        thesis_u, stance_u, missing = [], [], []
        vrows = []
        for codes, res, cl, tpath in outs:
            llm_rows.append(_llm_rec(run_id, task, trade_date, cl, res, "verdict", tpath))
            turn = res.decision or {}
            got = {str(v["code"]): v for v in turn.get("verdicts") or [] if str(v["code"]) in codes}
            verdicts.update(got)
            thesis_u += turn.get("thesis_updates") or []
            stance_u += turn.get("stance_updates") or []
            missing += [c for c in codes if c not in got]
            for c in codes:
                vrows.append((c, got.get(c), res.status, res.error))
        if an.usage["calls"]:
            llm_rows.append(_llm_rec(run_id, task, trade_date, an.client, an.usage, "analyze"))
        stages = {"verdict_batches": len(outs), "verdicts": len(verdicts), "missing": len(missing), "analyze": an.calls}
        ev_all = evidence | an.keys
        draft = {"task": task, "trade_date": trade_date, "slot": slot,
                 "market_view": {"summary": "（逐股结论汇总，待聚合阶段给出大盘判断）"},
                 "actions": [_as_action(verdicts[c]) for c in ctx_doc["blocks"]["order"] if c in verdicts],
                 "thesis_updates": thesis_u, "stance_updates": stance_u}
        draft_vr = V.check(draft, limits, ev_all, sent, thesis_items, held)
        with db.session() as conn:
            for c, v, st_, err in vrows:
                conn.execute("INSERT OR REPLACE INTO stock_verdicts(id, trade_date, task, slot, run_id, code, action, payload, status, "
                             "error, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                             (f"{did}-{c}", trade_date, task, slot, run_id, c, (v or {}).get("action"), C.dumps(v, None),
                              "ok" if v else "failed", err, C.iso()))
        agg_md = _aggregate_md(ctx_doc, verdicts, missing, draft_vr, thesis_u, stance_u, an)
        runner = FunctionRunner(task, {"trade_date": trade_date, "slot": slot})
        system = build_system(task, trade_date, slot, runner)
        tpath = transcript_path(trade_date, run_id)
        res = run_decision_loop(client=client, system=system, context_md=agg_md, runner=runner,
                                validate=lambda d: V.check(d, limits, ev_all, sent, thesis_items, held),
                                limits=_limits(tcfg, tcfg.get("decision_max_steps", 8)), transcript_path=tpath, budget_check=budget,
                                meta={"task": task, "stage": "decision", "trade_date": trade_date, "slot": slot, "run_id": run_id,
                                      "model": getattr(client, "model", None), "prompt_version": PROMPT_VERSION,
                                      "context_sha256": C.sha256_text(agg_md)})
        decision, vr, status, error = res.decision, res.validation, res.status, res.error
        if decision is None and draft["actions"]:
            decision = dict(draft, market_view={"summary": f"聚合阶段未给出决策（{(res.error or '')[:120]}），按逐股结论汇总"})
            vr, status = draft_vr, "partial"
        llm_rows.append(_llm_rec(run_id, task, trade_date, client, res, "decision", tpath))
        ctx_sha = C.sha256_text(agg_md)
    else:
        runner = FunctionRunner(task, {"trade_date": trade_date, "slot": slot})
        system = build_system(task, trade_date, slot, runner)
        tpath = transcript_path(trade_date, run_id)
        res = run_decision_loop(client=client, system=system, context_md=ctx_md, runner=runner,
                                validate=lambda d: V.check(d, limits, evidence, sent, thesis_items, held), limits=_limits(tcfg),
                                transcript_path=tpath, budget_check=budget,
                                meta={"task": task, "trade_date": trade_date, "slot": slot, "run_id": run_id,
                                      "model": getattr(client, "model", None), "provider": getattr(client, "provider", None),
                                      "prompt_version": PROMPT_VERSION, "context_sha256": C.sha256_text(ctx_md)})
        decision, vr, status, error = res.decision, res.validation, res.status, res.error
        llm_rows.append(_llm_rec(run_id, task, trade_date, client, res, "decision", tpath))
        ctx_sha = C.sha256_text(ctx_md)

    # ---- 汇总用量（日志 / 返回值）
    tot = {k: sum((r.get(k) or 0) for r in llm_rows) for k in ("steps", "requests", "invalid_outputs", "revisions", "input_tokens",
                                                               "output_tokens", "cache_read_tokens", "latency_ms", "cost_usd")}
    llm = {**llm_rows[-1], **tot, "stages": stages or None}
    acts = list(vr.actions if vr else [])
    for a in acts:
        if not a.get("name") and (limits.get(str(a.get("code"))) or {}).get("name"):
            a["name"] = limits[str(a["code"])]["name"]
    kept = [a for a in acts if a["validation"] != "rejected"]
    degraded = (ctx_doc.get("run") or {}).get("degraded") or []
    with db.session() as conn:
        ids = [records.save_llm_call(conn, r) for r in llm_rows]
        records.save_decision(conn, task=task, trade_date=trade_date, slot=slot, run_id=run_id, llm_call_id=ids[-1],
                              context_sha256=ctx_sha, prompt_version=PROMPT_VERSION, payload=decision, status=status,
                              advices=acts, late_tag=late, degraded=degraded, error=error)
    applied = apply_updates(trade_date, did, vr.thesis_updates if vr else [], vr.stance_updates if vr else []) if decision else []
    if decision and staged:
        from fw import plans as PL
        applied += PL.apply_flags(kept, did)

    # ---- 本次信号（日志写全部；通知只用变化）
    sig_doc, sig_changes, sig_md = None, [], []
    if task in STAGED:
        from fw.signals import build as SB
        from fw.signals import render as SR
        sig_doc = DailyPack(trade_date).read(f"signals/cards_{SB.run_tag(task, slot)}.json")
        held_codes = [c for c, v in limits.items() if v.get("held")]
        sig_changes, sig_md = SR.changes(sig_doc, held_codes), SR.log_md(sig_doc, held_codes)

    # ---- 通知：盘前 / 盘中只在有操作建议（buy / sell / t_pair 且 qty>0）或信号变化（大盘 + 持仓）时发
    nstatus = None
    muted = []
    if decision is None:
        nstatus = OUT.alert(f"{R.TITLE.get(task, task)}无决策", error or "模型未给出合格决策", trade_date,
                            R.data_summary(ctx_doc), dedup_key=f"{did}-nodecision") if notify else "未发送（notify=False）"
    else:
        # 已读（控制台持仓总览，同交易日同股同动作）的建议不再推送；推送前才读，分析期间新标的已读也生效
        if task in STAGED:
            with db.session() as conn:
                read = records.advice_read_keys(conn, trade_date)
        else:
            read = set()

        def is_read(a):
            return (str(a.get("code")), a.get("action")) in read
        live = [a for a in kept if a["action"] in R.ACTIONABLE and (a.get("qty") or 0) > 0]
        actionable = [a for a in live if not is_read(a)]
        muted = [a for a in live if is_read(a)]
        if task in STAGED:
            want = bool(actionable or sig_changes)
        else:
            want = (decision.get("notify") or {}).get("send", False)
        if notify and want:
            text = R.notify_text(task, trade_date, slot, decision, [a for a in acts if not is_read(a)], changes=sig_changes,
                                 late=late, degraded=degraded, shadow=C.is_shadow(), muted=len(muted))
            nstatus = OUT.notify("advice" if task in STAGED else "review", text, did, did)
            if nstatus.startswith(("sent", "shadow")):
                with db.session() as conn:
                    records.mark_advices_sent(conn, did, skip=read)
        else:
            nstatus = ("未发送（建议均已读，无信号变化）" if task in STAGED and not want and muted
                       else "未发送（无操作建议与信号变化）" if task in STAGED and not want
                       else "未发送（notify=False）" if not notify else "未发送（决策要求不发）")
    OUT.append_log(trade_date, R.log_section(task, trade_date, slot, decision,
                                             {"actions": acts, "error": error,
                                              "thesis_updates": vr.thesis_updates if vr else [],
                                              "stance_updates": vr.stance_updates if vr else [],
                                              "dropped_updates": vr.dropped_updates if vr else []},
                                             late=late, degraded=degraded, llm=llm, notify_status=nstatus,
                                             shadow=C.is_shadow(), signals_md=sig_md, muted=muted))
    return {"decision_id": did, "status": status, "actions": len(acts), "counts": vr.counts if vr else None, "notify": nstatus,
            "steps": tot["steps"], "error": error, "applied": applied, "stages": stages or None,
            "transcript": C.relpath(transcript_path(trade_date, run_id))}
