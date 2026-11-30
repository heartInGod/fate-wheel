#!/usr/bin/env python3
"""fate-wheel 后台系统命令行（经 main.py 调用：`fw store ...` / `fw ctl ...` / `fw step ...`）。

  fw store status                 各表行数、最近一次文件同步
  fw store holding list           当前持仓（含 T+1 推导后的可用数量）
  fw store holding set 代码 [--shares N] [--available N] [--cost P] [--base-date D] [--name 名称] [--market 市场]
                       [--currency CNY|HKD] [--stance 定位]
                                  按券商快照新增 / 更新持仓（只改给出的字段；新建必须给 --shares，可用默认等于持仓）
  fw store holding rm 代码          清仓后移出持仓表（历史保留在 holdings_history）
  fw store watch list             当前自选股
  fw store watch add 代码... [--name 名称] [--note 关注要点]
                                  手工加入自选股（来源 manual，周度选股整体替换时保留）；长线复查后通过准入且在买入区
                                  （或有政策分）的会出现在控制台候选区
  fw store watch rm 代码...         移出自选股（手工加的只能这样移出）
  fw store op add 买入|卖出 代码 数量 价格 [--date D] [--time HH:MM] [--note 备注] [--advice ID] [--force]
                                  录入成交（同 fw record-op）
  fw store account set 总资产 [--cash 现金] [--mv 市值] [--pnl 浮盈亏] [--ratio 仓位] [--date D]
  fw store reconcile              按成交流水对账持仓，列出差异
  fw store import                 thesis.json / 旧 signals jsonl → fw.db（幂等；flow 开始时自动执行）
  fw store export-csv [目录]       导出人可读的 CSV 副本（默认 data/backup/csv-<日期>/；系统不读这些文件）
  fw store backup                 在线备份 fw.db

  fw ctl status [--date D]        今日各作业运行与步骤、调度（下次触发 / 暂停）、后台是否在线、最近命令、通知与 LLM 用量
                                  （只读 fw.db，不需要连后台）
  fw ctl run <作业> [--date D] [--slot HH:MM] [--no-llm] [--force] [--wait] [--local]
                                  手动触发一次：写命令队列，后台一秒内执行（--wait 等到结束；--local 在当前进程直接运行，排障用）
  fw ctl pause|resume <作业>      暂停 / 恢复定时（写 job_control，后台不在线时下次启动生效）
  fw ctl llm [--date D]           当日 LLM 调用、token、费用
  fw ctl decisions [--date D]     当日决策与校验结果

  fw step <overnight|archives|main|compute|gate|context|research|decide|intraday|review> [--date D] [--slot HH:MM] [--task T]
                                  不经后台单独跑一步（排障用）
"""
from __future__ import annotations

import argparse
import json
import os
import sys

_SRC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

import fw  # noqa: E402,F401
from fw import common as C  # noqa: E402

VENV_PY = os.path.join(C.ROOT, ".venv", "bin", "python")


def _need_venv():
    """APScheduler 只装在项目 .venv：系统 python3 调用时切到 .venv 重新执行。"""
    try:
        import apscheduler  # noqa: F401
        return
    except ImportError:
        pass
    if os.path.exists(VENV_PY) and os.path.realpath(sys.executable) != os.path.realpath(VENV_PY):
        os.execv(VENV_PY, [VENV_PY, os.path.join(C.ROOT, "main.py"), *sys.argv_orig])
    print("需要项目 .venv（uv sync）才能运行此命令", file=sys.stderr)
    sys.exit(2)


def _p(obj):
    print(json.dumps(obj, ensure_ascii=False, indent=1, default=str))


# ================================================================ store

def cmd_store(a):
    from fw.store import db, ledger
    if a.sub == "import":
        _p(ledger.import_files(by="cli"))
    elif a.sub == "reconcile":
        _p(ledger.reconcile())
    elif a.sub == "export-csv":
        out = a.args[0] if a.args else os.path.join(C.ROOT, "data", "backup", f"csv-{C.compact_date(C.today_str())}")
        _p(ledger.export_csv(out))
    elif a.sub == "backup":
        _p(db.backup(os.path.join(C.ROOT, "data", "backup", f"fw-{C.compact_date(C.today_str())}.db")))
    elif a.sub == "status":
        with db.session() as conn:
            tabs = [r["name"] for r in db.rows(conn, "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
            _p({"db": db.db_path(), "mode": C.system_config().get("mode"),
                "tables": {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in tabs},
                "last_import": json.loads(db.get_meta(conn, "ledger.last_import", "null") or "null")})
    elif a.sub == "holding" and a.args[:1] == ["list"]:
        _p(ledger.holdings_rows())
    elif a.sub == "holding" and a.args[:1] == ["set"] and len(a.args) >= 2:
        fields = {"shares": a.shares, "available_base": a.available, "cost": a.cost, "base_date": a.base_date,
                  "name": a.name, "market_type": a.market, "currency": a.currency, "stance": a.stance}
        with db.session() as conn:
            try:
                _p(ledger.set_holding(conn, a.args[1], by="cli", **fields))
            except ValueError as e:
                sys.exit(str(e))
    elif a.sub == "holding" and a.args[:1] == ["rm"] and len(a.args) >= 2:
        with db.session() as conn:
            _p({"removed": ledger.remove_holding(conn, a.args[1], by="cli")})
    elif a.sub == "watch" and a.args[:1] == ["list"]:
        _p(ledger.watchlist_rows())
    elif a.sub == "watch" and a.args[:1] == ["add"] and len(a.args) >= 2:
        with db.session() as conn:
            _p([ledger.add_watch(conn, c, name=a.name if len(a.args) == 2 else "", focus=a.note or "", by="cli")
                for c in a.args[1:]])
    elif a.sub == "watch" and a.args[:1] == ["rm"] and len(a.args) >= 2:
        with db.session() as conn:
            _p({c: ledger.remove_watch(conn, c, by="cli") for c in a.args[1:]})
    elif a.sub == "op" and a.args[:1] == ["add"] and len(a.args) >= 5:
        _, side, code, qty, price = a.args[:5]
        side = {"买入": "buy", "买": "buy", "buy": "buy", "卖出": "sell", "卖": "sell", "sell": "sell"}[side]
        with db.session() as conn:
            try:
                rid = ledger.add_operation(conn, trade_date=a.date or C.today_str(), trade_time=a.time, side=side, code=code,
                                           qty=float(qty), price=float(price), note=a.note, advice_id=a.advice, by="cli",
                                           check_available=not a.force)
            except ValueError as e:
                sys.exit(str(e))
            code_n = ledger.norm_code(code)
            _p({"operation_id": rid, "holdings": [h for h in ledger.holdings_rows(conn) if h["code"] == code_n]})
    elif a.sub == "account" and a.args[:1] == ["set"] and len(a.args) >= 2:
        with db.session() as conn:
            _p({"id": ledger.add_account_snapshot(conn, as_of_date=a.date or C.today_str(), total_assets=float(a.args[1]),
                                                   cash=a.cash, market_value=a.mv, float_pnl=a.pnl, position_ratio=a.ratio,
                                                   by="cli")})
    else:
        print(__doc__)


# ================================================================ ctl

def _schedule_status() -> dict:
    """调度表的下次触发（按代码里的 cron 现算）+ 暂停开关 + 后台心跳。不连后台进程。"""
    from fw import control
    from fw.flows import schedule as S
    now = C.now()
    paused = control.paused_jobs()
    alive, hb = control.daemon_alive()
    jobs = []
    for spec in S.JOBS.values():
        nxt = S.next_fire(spec, now)
        jobs.append({"job": spec.name, "paused": spec.name in paused,
                     "next": None if spec.name in paused or not nxt else nxt.strftime("%m-%d %H:%M")})
    return {"daemon": {"alive": alive, **(hb or {})}, "jobs": jobs}


def _payload(a, d) -> dict:
    p = {}
    if a.date:
        p["trade_date"] = d
    if a.slot:
        p["slot"] = a.slot
    if a.force:
        p["force"] = True
    if a.no_llm:
        p["decide_llm"] = False
    return p


def _run_local(job: str, payload: dict):
    """在当前进程直接跑一次（不经后台；排障用）。run_id 带 -local，不与定时 / 手动运行冲突。"""
    import asyncio
    from fw.daemon import Daemon
    from fw.flows import schedule as S

    async def go():
        ctx = Daemon(threads=4).make_ctx(job, "manual", C.now().replace(microsecond=0), payload)
        ctx = ctx.with_(run_id=ctx.run_id + "-local")
        return await S.execute(ctx)
    return asyncio.run(go())


def cmd_ctl(a):
    from fw.store import db, records
    d = C.norm_date(a.date) if a.date else C.today_str()
    if a.sub == "status":
        from fw import control
        with db.session() as conn:
            runs = records.runs_on(conn, d)
            steps = db.rows(conn, "SELECT run_id, step, attempt, status, error FROM job_steps WHERE run_id IN "
                                  f"({','.join('?' * len(runs))}) ORDER BY started_at", [r["run_id"] for r in runs]) if runs else []
            notes = db.rows(conn, "SELECT kind, dedup_key, status, sent_at FROM notifications WHERE sent_at LIKE ? ORDER BY id", (d + "%",))
            llm = records.llm_usage(conn, d)
        bad = {}
        for s in steps:
            if s["status"] not in ("completed", "running"):
                bad.setdefault(s["run_id"], []).append(f"{s['step']}#{s['attempt']} {s['status']}" + (f"：{s['error'][:120]}" if s["error"] else ""))
        _need_venv()
        _p({"date": d, "mode": C.system_config().get("mode"), **_schedule_status(),
            "runs": [{**{k: r.get(k) for k in ("flow", "trigger", "status", "phase", "started_at", "ended_at", "late_tag", "degraded")},
                      **({"steps_not_ok": bad[r["run_id"]]} if r["run_id"] in bad else {})} for r in runs],
            "commands": control.recent(5), "notifications": notes, "llm": llm})
    elif a.sub == "run":
        from fw import control
        job = a.args[0] if a.args else ""
        payload = _payload(a, d)
        _need_venv()
        if a.local:
            _p(_run_local(job, payload))
            return
        try:
            cid = control.enqueue(job, "run", payload)
        except ValueError as e:
            sys.exit(str(e))
        alive, _ = control.daemon_alive()
        out = {"command_id": cid, "job": job, "payload": payload}
        if not alive:
            out["warning"] = "后台心跳超过 90 秒没有更新：fw-daemon 可能没在运行（fw start）；命令 10 分钟内没被接手会作废"
        if a.wait:
            r = control.wait(cid, timeout=12 * 3600, interval=2)
            out.update(status=r and r["status"], result=r and r["result"], error=r and r["error"])
        else:
            r = control.wait(cid, timeout=3, until=("running", "done", "failed"))
            out.update(status=r and r["status"], error=r and r["error"])
        _p(out)
    elif a.sub in ("pause", "resume"):
        from fw import control
        try:
            cid = control.enqueue(a.args[0] if a.args else "", a.sub)
        except ValueError as e:
            sys.exit(str(e))
        r = control.wait(cid, timeout=3)
        _p({"command_id": cid, "job": a.args[0], "paused": a.sub == "pause", "applied": bool(r and r["status"] == "done"),
            "note": "" if r and r["status"] == "done" else "已写入 job_control：后台不在线，下次启动时生效"})
    elif a.sub == "llm":
        with db.session() as conn:
            _p({"usage": records.llm_usage(conn, d), "calls": db.rows(conn, "SELECT task, model, steps, requests, invalid_outputs, revisions, "
                                                                          "input_tokens, output_tokens, cost_usd, latency_ms, status, error "
                                                                          "FROM llm_calls WHERE trade_date=? ORDER BY created_at", (d,))})
    elif a.sub == "decisions":
        with db.session() as conn:
            for dc in records.decisions_on(conn, d):
                print(f"== {dc['id']} {dc['status']} {dc.get('error') or ''}")
                for x in dc["advices"]:
                    print(f"  {x['code']} {x.get('name') or ''} {x['action']} {x.get('qty')} {x.get('zone_lo')}~{x.get('zone_hi')} "
                          f"[{x['validation']}] {x.get('validation_note') or ''} {x.get('flags') or ''}")
    else:
        print(__doc__)


# ================================================================ step

def cmd_step(a):
    d = C.norm_date(a.date) if a.date else C.today_str()
    rid = f"step-{a.sub}-{C.now().strftime('%H%M%S')}"
    if a.sub == "overnight":
        from fw import collectors as X
        _p(X.collect_overnight(d, rid))
    elif a.sub == "archives":
        from fw import collectors as X
        _p(X.sync_archives(d, rid))
    elif a.sub == "main":
        from fw import collectors as X
        _p(X.collect_main(d, rid))
    elif a.sub == "intraday":
        from fw import collectors as X, compute
        _p(X.collect_intraday(d, a.slot, rid))
        _p(compute.compute_intraday(d, a.slot, rid))
    elif a.sub == "compute":
        from fw import compute
        _p(compute.compute_premarket(d, rid))
    elif a.sub == "gate":
        from fw import compute
        _p(compute.data_gate(d, rid))
    elif a.sub == "context":
        from fw.agent import context
        _p(context.build(d, a.task or "premarket", a.slot, job_run_id=rid))
    elif a.sub == "research":
        from fw.agent import research
        _p(research.research_digest(d, rid))
    elif a.sub == "decide":
        from fw.agent import tasks
        _p(tasks.decide(d, a.task or "premarket", a.slot, run_id=rid))
    elif a.sub == "review":
        from fw import jobs
        _p(jobs.evaluate_advices(d))
        _p(jobs.build_review_context(d, a.task or "review"))
    else:
        print(__doc__)


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    sys.argv_orig = argv  # _need_venv() 换解释器时原样传回 main.py
    ap = argparse.ArgumentParser(add_help=False)
    ap.add_argument("group", nargs="?")
    ap.add_argument("sub", nargs="?")
    ap.add_argument("args", nargs="*")
    for opt in ("--date", "--slot", "--task", "--time", "--note", "--advice", "--ratio",
                "--base-date", "--name", "--market", "--currency", "--stance"):
        ap.add_argument(opt)
    for opt in ("--cash", "--mv", "--pnl", "--shares", "--available", "--cost"):
        ap.add_argument(opt, type=float)
    for opt in ("--local", "--force", "--no-llm", "--wait"):
        ap.add_argument(opt, action="store_true")
    ap.add_argument("-h", "--help", action="store_true")
    a = ap.parse_args(argv)
    if a.help or not a.group:
        print(__doc__)
        return 0
    {"store": cmd_store, "ctl": cmd_ctl, "step": cmd_step}.get(a.group, lambda _a: print(__doc__))(a)
    return 0


if __name__ == "__main__":
    sys.exit(main())
