"""stock_selection flow：每周六 10:00 周度重选观察池（watchlist_selection_design.md 第 2 节）。

只做编排：守卫（运行日是周六、业务日期 = 上一交易日，规则见 config/guards.json）→ 同步台账 → 候选池 → 选股信号卡
→ LLM 初筛 / 下钻 / 逐只结论 / 定稿 → 整体替换 fw.db 自选股表 + history + 执行计划 → 重跑长线复查（core_auto.json）。
只更新观察池，不产生交易动作。
业务逻辑在 fw.selection（计算）与 fw.agent.selection（LLM 阶段与落盘）。
"""
from __future__ import annotations

import os
import sys

_SRC = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

import fw  # noqa: E402,F401
from prefect import flow, task  # noqa: E402

from fw.flows.common import deadline_guard, mirror_end, mirror_start, on_flow_failure  # noqa: E402
from fw.flows.flows import _log, _net, _skip, legacy_core_review, sync_ledger  # noqa: E402


@task(name="build_universe", retries=1, retry_delay_seconds=120, timeout_seconds=1800, tags=["collect"])
def build_universe(d: str, run_id: str, codes: list | None = None) -> dict:
    from fw import selection
    with _net():
        return selection.build_universe(d, run_id, codes)


@task(name="compute_signals", retries=0, timeout_seconds=4 * 3600, tags=["collect"])
def compute_signals(d: str, uni: dict, run_id: str) -> dict:
    from fw import selection
    with _net():
        return selection.compute_signals(d, uni, run_id)


@task(name="select_decide", retries=0, timeout_seconds=4 * 3600, tags=["llm"])
def select_decide(select_date: str, d: str, uni: dict, sig: dict, run_id: str, write: bool) -> dict:
    from fw.agent import selection
    return selection.run_selection(select_date, d, run_id=run_id, job_run_id=run_id, uni=uni, sig=sig, write=write)


@flow(name="stock_selection", retries=0, timeout_seconds=10 * 3600, on_failure=[on_flow_failure], on_crashed=[on_flow_failure])
def stock_selection(trade_date: str | None = None, force: bool = False, codes: list | None = None, write: bool = True) -> dict:
    """trade_date：业务日期（默认上一交易日）；codes：只在给定代码里选（回放 / 测试）；write=False 只算不落盘。"""
    g = deadline_guard("stock_selection", trade_date, force=force)
    if g.skip:
        return _skip(g)
    mirror_start(g)
    d, rid = g.trade_date, g.run_id
    select_date = g.scheduled.date().isoformat()
    sync_ledger()
    uni = build_universe(d, rid, codes)
    sig = compute_signals(d, uni, rid)
    _log().info("候选 %s 只（全市场 %s，来源 %s%s）", len(sig["cards"]), uni["count"], uni["source"], "，旧快照" if uni["stale"] else "")
    out = select_decide(select_date, d, uni, sig, rid, write)
    if write and (out.get("written") or {}).get("rows"):
        # 观察池换了：立即重跑长线复查，让 core_auto.json（自选股页与个股详情的「候选」唯一来源）跟上新名单
        out["core_review"] = legacy_core_review(d)
    mirror_end(g, "completed", {k: v for k, v in out.items() if k != "history"})
    return out
