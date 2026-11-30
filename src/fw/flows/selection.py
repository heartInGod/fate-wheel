'''stock_selection：每周六 10:00 周度重选观察池（watchlist_selection_design.md 第 2 节）。

只做编排：守卫（运行日是周六、业务日期 = 上一交易日，规则见 config/guards.json）→ 同步台账 → 候选池 → 选股信号卡
→ LLM 初筛 / 下钻 / 逐只结论 / 定稿 → 整体替换 fw.db 自选股表 + history + 执行计划 → 重跑长线复查（core_auto.json）。
只更新观察池，不产生交易动作。
业务逻辑在 fw.selection（计算）与 fw.agent.selection（LLM 阶段与落盘）。
作业参数（ctx.params）：codes 只在给定代码里选（回放 / 测试）；write=False 只算不落盘。
'''
from __future__ import annotations

import asyncio

from fw.flows import runner
from fw.flows.common import mirror_start
from fw.flows.flows import SYNC, _log, finish, guard, legacy_core_review, skip
from fw.flows.runner import RunContext, StepSpec


def build_universe(ctx, r) -> dict:
    from fw import selection
    return selection.build_universe(ctx.trade_date, ctx.run_id, ctx.params.get('codes'))


def compute_signals(ctx, r) -> dict:
    from fw import selection
    return selection.compute_signals(ctx.trade_date, r['build_universe'], ctx.run_id)


def select_decide(ctx, r) -> dict:
    from fw.agent import selection
    uni, sig = r['build_universe'], r['compute_signals']
    _log().info('候选 %s 只（全市场 %s，来源 %s%s）', len(sig['cards']), uni['count'], uni['source'], '，旧快照' if uni['stale'] else '')
    return selection.run_selection(ctx.scheduled_at.date().isoformat(), ctx.trade_date, run_id=ctx.run_id, job_run_id=ctx.run_id,
                                   uni=uni, sig=sig, write=ctx.params.get('write', True))


SELECTION = [
    SYNC,
    StepSpec('build_universe', build_universe, timeout_s=1800, retries=1, delays=(120,), net=True, depends_on=('sync_ledger',)),
    StepSpec('compute_signals', compute_signals, timeout_s=4 * 3600, net=True, depends_on=('build_universe',)),
    StepSpec('select_decide', select_decide, timeout_s=4 * 3600, llm=True, depends_on=('compute_signals',)),
]
CORE_REVIEW = [StepSpec('legacy_core_review', legacy_core_review, timeout_s=3600)]


async def run_selection(ctx: RunContext) -> dict:
    g, ctx = await guard(ctx, 'stock_selection')
    if g.skip:
        return await skip(g)
    await asyncio.to_thread(mirror_start, g)
    out = (await runner.run(SELECTION, ctx))['select_decide']
    if ctx.params.get('write', True) and (out.get('written') or {}).get('rows'):
        # 观察池换了：立即重跑长线复查，让 core_auto.json（自选股页与个股详情的「候选」唯一来源）跟上新名单
        out['core_review'] = (await runner.run(CORE_REVIEW, ctx))['legacy_core_review']
    await finish(g, {k: v for k, v in out.items() if k != 'history'})
    return out
