#!/usr/bin/env python3
"""fate-wheel 后台系统命令行（经 main.py 调用：`fw store ...` / `fw ctl ...` / `fw flows ...` / `fw step ...`）。

  fw store status                 各表行数、最近一次文件同步
  fw store holding list           当前持仓（含 T+1 推导后的可用数量）
  fw store holding set 代码 [--shares N] [--available N] [--cost P] [--base-date D] [--name 名称] [--market 市场]
                       [--currency CNY|HKD] [--stance 定位]
                                  按券商快照新增 / 更新持仓（只改给出的字段；新建必须给 --shares，可用默认等于持仓）
  fw store holding rm 代码          清仓后移出持仓表（历史保留在 holdings_history）
  fw store op add 买入|卖出 代码 数量 价格 [--date D] [--time HH:MM] [--note 备注] [--advice ID] [--force]
                                  录入成交（同 fw record-op）
  fw store account set 总资产 [--cash 现金] [--mv 市值] [--pnl 浮盈亏] [--ratio 仓位] [--date D]
  fw store reconcile              按成交流水对账持仓，列出差异
  fw store import                 thesis.json / 旧 signals jsonl → fw.db（幂等；flow 开始时自动执行）
  fw store export-csv [目录]       导出人可读的 CSV 副本（默认 data/backup/csv-<日期>/；系统不读这些文件）
  fw store backup                 在线备份 fw.db

  fw ctl status [--date D]        今日各 flow 运行状态、下一次触发、worker 是否在线、通知与 LLM 用量
  fw ctl run <flow> [--date D] [--slot HH:MM] [--local] [--no-llm] [--force]
                                  手动触发一次 flow（默认经 Prefect 部署；--local 在当前进程直接运行）
  fw ctl pause|resume <deployment>
  fw ctl llm [--date D]           当日 LLM 调用、token、费用
  fw ctl decisions [--date D]     当日决策与校验结果
  fw ctl reap                     把 Prefect 里残留的 运行中 / 待运行 flow run 标记为崩溃并释放部署并发槽位
                                  （worker 启动前自动执行：旧 worker 被重启时，它的子进程已一并结束）

  fw flows deploy [--paused]      注册/更新全部定时部署（src/fw/flows/deployments.py）

  fw step <overnight|archives|main|compute|gate|context|research|decide|intraday|review> [--date D] [--slot HH:MM] [--task T]
                                  不经 Prefect 单独跑一步（排障用）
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

# 命令行连正式 Prefect server（与 systemd 单元一致）；未设置时 Prefect 会起临时 server，查不到部署
os.environ.setdefault("PREFECT_API_URL", C.system_config().get("prefect_api") or "http://127.0.0.1:4200/api")
os.environ.setdefault("PREFECT_HOME", os.path.expanduser("~/.fate-wheel/prefect"))


def _need_venv():
    """Prefect / jsonschema 只装在项目 .venv：系统 python3 调用时切到 .venv 重新执行。"""
    try:
        import prefect  # noqa: F401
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

def _prefect_status(d):
    import asyncio
    from prefect.client.orchestration import get_client

    async def run():
        out = {"deployments": [], "workers": []}
        async with get_client() as client:
            for dep in await client.read_deployments():
                nxt = None
                try:
                    from prefect.client.schemas.filters import DeploymentFilter, DeploymentFilterId, FlowRunFilter, FlowRunFilterState, FlowRunFilterStateType
                    from prefect.client.schemas.sorting import FlowRunSort
                    runs = await client.read_flow_runs(
                        deployment_filter=DeploymentFilter(id=DeploymentFilterId(any_=[dep.id])),
                        flow_run_filter=FlowRunFilter(state=FlowRunFilterState(type=FlowRunFilterStateType(any_=["SCHEDULED"]))),
                        sort=FlowRunSort.EXPECTED_START_TIME_ASC, limit=1)
                    nxt = runs[0].expected_start_time.astimezone(C.TZ).strftime("%m-%d %H:%M") if runs else None
                except Exception:  # noqa: BLE001
                    pass
                out["deployments"].append({"name": dep.name, "paused": dep.paused, "next": nxt})
            try:
                for w in await client.read_workers_for_work_pool(os.environ.get("FW_WORK_POOL", "fw-local")):
                    out["workers"].append({"name": w.name, "status": str(w.status), "last_heartbeat":
                                           w.last_heartbeat_time.astimezone(C.TZ).strftime("%m-%d %H:%M:%S") if w.last_heartbeat_time else None})
            except Exception as e:  # noqa: BLE001
                out["workers_error"] = str(e)[:200]
        return out
    try:
        return asyncio.run(run())
    except Exception as e:  # noqa: BLE001
        return {"error": f"Prefect API 不可用：{e}"[:300]}


def reap_orphans() -> dict:
    """worker（重）启动前调用：此时不可能有真正在跑的部署 flow run，残留的 RUNNING / PENDING / CANCELLING 都是孤儿。
    不清理的话它们一直占着部署并发槽位（CANCEL_NEW），之后的定时运行会被全部取消。"""
    import asyncio
    from prefect.client.orchestration import get_client
    from prefect.client.schemas.filters import (FlowRunFilter, FlowRunFilterDeploymentId, FlowRunFilterState,
                                                FlowRunFilterStateType)
    from prefect.states import Crashed
    from fw.store import db

    async def run():
        async with get_client() as client:
            runs = await client.read_flow_runs(flow_run_filter=FlowRunFilter(
                state=FlowRunFilterState(type=FlowRunFilterStateType(any_=["RUNNING", "PENDING", "CANCELLING"])),
                deployment_id=FlowRunFilterDeploymentId(is_null_=False)))   # 只管 worker 跑的部署运行；--local 运行在自己的进程里
            for r in runs:
                await client.set_flow_run_state(r.id, Crashed(message="worker 重启时仍未结束，已中断（fw ctl reap）"), force=True)
            return [(str(r.id), r.name, r.expected_start_time.astimezone(C.TZ).strftime("%m-%d %H:%M") if r.expected_start_time else "")
                    for r in runs]
    try:
        runs = asyncio.run(run())
    except Exception as e:  # noqa: BLE001
        return {"error": f"Prefect API 不可用：{e}"[:300]}
    if runs:
        with db.session() as conn:
            for rid, _, _ in runs:
                conn.execute("UPDATE job_runs SET status='failed', ended_at=?, summary=? WHERE run_id=? AND status='running'",
                             (C.iso(), C.dumps({"error": "worker 重启，运行中断（fw ctl reap）"}, None), rid))
    return {"crashed": [{"id": i, "name": n, "expected": t} for i, n, t in runs]}


def cmd_ctl(a):
    from fw.store import db, records
    d = C.norm_date(a.date) if a.date else C.today_str()
    if a.sub == "status":
        with db.session() as conn:
            runs = records.runs_on(conn, d)
            notes = db.rows(conn, "SELECT kind, dedup_key, status, sent_at FROM notifications WHERE sent_at LIKE ? ORDER BY id", (d + "%",))
            llm = records.llm_usage(conn, d)
        out = {"date": d, "mode": C.system_config().get("mode"),
               "runs": [{k: r[k] for k in ("flow", "status", "started_at", "ended_at", "late_tag", "degraded")} for r in runs],
               "notifications": notes, "llm": llm}
        try:
            import prefect  # noqa: F401
            out["prefect"] = _prefect_status(d)
        except ImportError:
            out["prefect"] = "（系统 python3 没装 prefect：用 .venv/bin/python main.py ctl status 查看）"
        _p(out)
    elif a.sub == "run":
        flow_name = a.args[0]
        params = {}
        if a.date:
            params["trade_date"] = d
        if a.slot:
            params["slot"] = a.slot
        if a.force:
            params["force"] = True
        if a.no_llm:
            params["decide_llm"] = False
        _need_venv()
        if a.local:
            from fw.flows import flows as F
            from fw.flows import selection as FS
            fn = getattr(F, flow_name, None) or getattr(FS, flow_name)
            if flow_name == "stock_selection":
                params.pop("decide_llm", None)
            _p(fn(**params))
        else:
            from prefect.deployments import run_deployment
            fr = run_deployment(f"{flow_name}/{flow_name}", parameters=params, timeout=0)
            _p({"flow_run_id": str(fr.id), "name": fr.name, "ui": f"http://127.0.0.1:4200/runs/flow-run/{fr.id}"})
    elif a.sub in ("pause", "resume"):
        _need_venv()
        import asyncio
        from prefect.client.orchestration import get_client

        async def run():
            async with get_client() as client:
                dep = await client.read_deployment_by_name(f"{a.args[0]}/{a.args[0]}")
                if a.sub == "pause":
                    await client.pause_deployment(dep.id)
                else:
                    await client.resume_deployment(dep.id)
                return {"deployment": dep.name, "paused": a.sub == "pause"}
        _p(asyncio.run(run()))
    elif a.sub == "reap":
        _need_venv()
        _p(reap_orphans())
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


# ================================================================ flows / step

def cmd_flows(a):
    _need_venv()
    if a.sub == "deploy":
        from fw.flows.deployments import deploy_all
        for line in deploy_all(paused=a.paused):
            print(line)
    else:
        print(__doc__)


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
    for opt in ("--local", "--force", "--no-llm", "--paused"):
        ap.add_argument(opt, action="store_true")
    ap.add_argument("-h", "--help", action="store_true")
    a = ap.parse_args(argv)
    if a.help or not a.group:
        print(__doc__)
        return 0
    {"store": cmd_store, "ctl": cmd_ctl, "flows": cmd_flows, "step": cmd_step}.get(a.group, lambda _a: print(__doc__))(a)
    return 0


if __name__ == "__main__":
    sys.exit(main())
