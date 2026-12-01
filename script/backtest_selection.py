#!/usr/bin/env python3
'''周度选股回测（script/backtest_selection.py）

做什么：用 --months 个月前（asof）的数据让模型按现行选股逻辑挑 20 只，验证随后 --months 个月能否达到各自的预期收益；
未达标的让模型复盘（原因 + 缺失的信号），补充信号后在同一 asof 重新挑选。指标：达标率 = 达标只数 / 20（每轮都算，最后一轮为最终指标）。

防未来函数（回测的前提）：
  1 日 K 只取 <= asof 的部分；缓存在 cache/backtest/kline/，不碰生产 cache/kline（那里每只只留约 130 根，回看不够 120 日）
  2 候选池 = 最近一份全市场快照的名称 / 行业；价格类字段（现价、成交额、市值、PE）用 asof 日 K 重建，市值、PE 按价格比例折算，是近似
  3 季报取 asof 时已披露的最新报告期（不是 IH.periods() 默认的今天）；政策事件只取 asof 前（现有事件最早 2026-11-03，asof 时为空）
  4 没有历史口径、会泄露未来的信号一律关闭并写明：分行业资金、个股资金流、两融、公告、公司资料；get_kline 以外的函数不开放
  5 复盘阶段模型能看到 asof 之后的走势，所以补充信号后的重选结果是样本内的；用 --holdout-asof 在另一个基准日做样本外验证
  已知偏差：候选池来自当前快照，asof 之后退市的股票不在池里（幸存者偏差）；ST 状态按当前名称判断
'''
from __future__ import annotations

import argparse
import datetime as dt
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, 'src'))

HIT_MODES = ('touch_close', 'touch_high', 'end')  # 窗口内收盘价曾达到 / 最高价曾达到 / 期末收益达到预期
CORE_MODES = ('three_month', 'prorate', 'raw')                   # 长线仓预期按 窗口月数/horizon_months 折算 / 不折算


def shift_months(d: dt.date, n: int) -> dt.date:
    y, m = divmod(d.year * 12 + d.month - 1 - n, 12)
    last = (dt.date(y + (m + 1) // 12, (m + 1) % 12 + 1, 1) - dt.timedelta(days=1)).day
    return dt.date(y, m + 1, min(d.day, last))


def parse_args(argv=None):
    p = argparse.ArgumentParser(description='周度选股回测：N 个月前选 20 只 → 验证达标率 → 复盘补信号 → 重选')
    p.add_argument('--asof', help='回测基准日 YYYY-MM-DD；默认今天往前 --months 个月后取最近交易日')
    p.add_argument('--months', type=int, default=3, help='验证窗口（月）')
    p.add_argument('--size', type=int, default=20, help='每轮选股只数')
    p.add_argument('--rounds', type=int, default=2, help='总轮数：第 1 轮现行逻辑，之后每轮 = 复盘 + 补信号 + 重选')
    p.add_argument('--hit-mode', choices=HIT_MODES, default='touch_high')
    p.add_argument('--core-mode', choices=CORE_MODES, default='three_month')
    p.add_argument('--holdout-asof', help='样本外验证：用最终的补充信号 / 复盘结论在另一个基准日再跑一轮')
    p.add_argument('--limit', type=int, default=0, help='调试：候选池只取前 N 只')
    p.add_argument('--fetch-only', action='store_true', help='只补历史日 K 缓存，不调模型')
    p.add_argument('--out', help='输出目录，默认 data/backtest/<asof>')
    return p.parse_args(argv)


# ---- S1 历史日 K（前复权，截至今天；复权只改价格水平不改比例，asof 之后的收益口径不受影响）
import json
from concurrent.futures import ThreadPoolExecutor

CACHE_DIR = os.path.join(ROOT, 'cache', 'backtest', 'kline')
HIST_BARS = 420  # asof 前约 330 根（够算 120 日指标 + MA60）+ 验证窗口约 65 根，留余量
INDEXES = ('sh000001', 'sh000300')


def _cache_path(code):
    return os.path.join(CACHE_DIR, f'{code}.json')


def _fetch_one(code, count=HIST_BARS, prefer_em=False):
    '''腾讯 newfqkline 与东财交替做主源（两站各自限速，交替后吞吐约翻倍），失败回退另一个；直接调底层函数，避免 quotes.kline 顺手写生产缓存。'''
    from fw.sources import quotes
    from fw.sources._http import DataSourceError
    sym, secid = quotes._kline_ids(code)
    order = ('em', 'tx') if prefer_em else ('tx', 'em')
    last = None
    for src in order:
        try:
            if src == 'em':
                return quotes._em_kline(secid, 'day', count, 'qfq')
            return quotes._tencent_kline(sym, 'day', count, 'qfq')
        except DataSourceError as e:
            last = e
    raise last


def load_hist(code):
    '''读回测缓存（不联网）→ 升序日 K；没有返回 []。'''
    try:
        with open(_cache_path(code), encoding='utf-8') as f:
            return json.load(f).get('rows') or []
    except (OSError, ValueError):
        return []


def _save_hist(code, rows):
    os.makedirs(CACHE_DIR, exist_ok=True)
    path = _cache_path(code)
    tmp = f'{path}.{os.getpid()}.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump({'fetched_at': dt.datetime.now().isoformat(timespec='seconds'), 'rows': rows}, f)
    os.replace(tmp, path)


def ensure_hist(codes, workers=4, refresh=False, max_age_days=2):
    '''补拉历史日 K；max_age_days 天内拉过的跳过（可断点续拉，隔天不用全部重拉）。腾讯 / 东财按序号交替做主源。返回 {fetched, cached, errors}。限速由 _http 统一控制，整体较慢。'''
    today = dt.date.today()
    todo, hit = [], 0
    for c in codes:
        try:
            with open(_cache_path(c), encoding='utf-8') as f:
                got = dt.date.fromisoformat(str(json.load(f).get('fetched_at', ''))[:10])
            if not refresh and (today - got).days <= max_age_days:
                hit += 1
                continue
        except (OSError, ValueError):
            pass
        todo.append(c)
    errs, ok = {}, 0

    def one(ic):
        i, c = ic
        try:
            return c, _fetch_one(c, prefer_em=(i % 2 == 1)), None
        except Exception as e:  # noqa: BLE001
            return c, None, str(e)[:160]
    with ThreadPoolExecutor(max_workers=max(1, min(workers, 4))) as ex:
        for i, (c, rows, e) in enumerate(ex.map(one, enumerate(todo)), 1):
            if rows:
                _save_hist(c, rows)
                ok += 1
            else:
                errs[c] = e or '无数据'
            if i % 100 == 0:
                print(f'  日K {i}/{len(todo)}，成功 {ok}，失败 {len(errs)}', flush=True)
    return {'fetched': ok, 'cached': hit, 'errors': errs}


def clip(rows, asof):
    '''<= asof 的部分：喂给模型和指标的日 K 只能从这里出。'''
    end = asof.isoformat()
    return [r for r in rows if str(r.get('date', ''))[:10] <= end]


def after(rows, asof):
    '''> asof 的部分：只给评估和复盘用。'''
    end = asof.isoformat()
    return [r for r in rows if str(r.get('date', ''))[:10] > end]


def trading_asof(asof):
    '''asof 当天或之前最近的交易日（以上证指数日 K 为准）。'''
    rows = clip(load_hist('sh000001'), asof)
    return dt.date.fromisoformat(rows[-1]['date'][:10]) if rows else asof


def snapshot_codes(limit=0):
    '''候选代码：最近一份全市场快照里剔除北交所 / ST / 市值 < 20 亿（比正式的 30 亿宽，asof 时市值不同，细筛在第 2 节按 asof 重建）。'''
    from fw.sources import universe as U
    snap = U.latest_snapshot() or {}
    rows = [r for r in snap.get('rows') or []
            if not str(r['code']).startswith(('8', '4', '92')) and 'ST' not in str(r.get('name', '')).upper()
            and (r.get('total_mv') or 0) >= 20e8]
    codes = [r['code'] for r in rows]
    return (codes[:limit] if limit else codes), snap

# ---- S2a 时点候选池 + PIT 季报 / 行业趋势 / 线索标签
import statistics


def _scale(v, k):
    return round(v * k, 2) if v is not None and k else v


def pit_universe(asof, codes, snap, cfg):
    '''asof 时点候选池：名称 / 行业 / 市场取最近快照，价格类字段用 asof 日 K 重建
    （市值 / PE / PB 按价格比例折算，忽略股本和盈利变化，是近似），再走正式的 screen_base。'''
    from fw.sources import universe as U
    by = {r['code']: r for r in snap.get('rows') or []}
    rows, rej = [], []
    for c in codes:
        r0, h = by.get(c), clip(load_hist(c), asof)
        if not r0 or len(h) < 2 or not h[-1].get('close') or not h[-2].get('close'):
            rej.append({'code': c, 'reason': 'asof 前日K不足'})
            continue
        close, pclose = h[-1]['close'], h[-2]['close']
        now = r0.get('price') or 0
        k = close / now if now > 0 else None
        rows.append({**r0, 'price': close, 'pct': round((close / pclose - 1) * 100, 2),
                     'amount': (h[-1].get('volume') or 0) * 100 * close, 'turnover_rate': None,
                     'total_mv': _scale(r0.get('total_mv'), k), 'float_mv': _scale(r0.get('float_mv'), k),
                     'pe_ttm': _scale(r0.get('pe_ttm'), k), 'pb': _scale(r0.get('pb'), k)})
    sc = U.screen_base(rows, cfg.get('screen') or {})
    return {'rows': sc['candidates'], 'rejected': rej + sc['rejected'], 'count': len(rows), 'stale': False,
            'source': 'snapshot+pit_kline', 'as_of': asof.isoformat()}


def pit_fundamentals(asof, errors):
    '''asof 时已披露的最新季报（IH.periods(asof)：9/1 起为半年报、11/1 起为三季报），缓存隔离到 cache/backtest/industry。'''
    from fw.engine import industry_heat as IH
    from fw.selection_themes import _f, _yoy
    _, _, q, q0 = IH.periods(asof)
    old = IH.CACHE
    IH.CACHE = os.path.join(ROOT, 'cache', 'backtest', 'industry')
    try:
        cur, prev = IH.fetch_period(q), IH.fetch_period(q0)
    except Exception as e:  # noqa: BLE001
        errors.append(f'季报接口不可用（{q}）：{str(e)[:100]}')
        return {}
    finally:
        IH.CACHE = old
    out = {}
    for code, (rev, np_, ind) in cur.items():
        p = prev.get(code) or [None, None, None]
        out[code] = {'period': q, 'industry': ind, 'np_yi': None if _f(np_) is None else round(_f(np_) / 1e8, 2),
                     'np_yoy': _yoy(np_, p[1]), 'rev_yoy': _yoy(rev, p[0])}
    return out


def pit_apply(asof, metrics, rows, c, errors):
    '''= selection_themes.apply 的时点版：季报取 asof 已披露；政策事件按 asof 衰减（现有事件都晚于 asof，自然为空）；不取分行业资金。'''
    from fw import selection_themes as TH
    tc = TH.cfg(c)
    fin = pit_fundamentals(asof, errors)
    ind_of = {k: (fin.get(k) or {}).get('industry') or (rows.get(k) or {}).get('industry') for k in metrics}
    trends = TH.industry_trends(metrics, ind_of, tc['strong_sector'])
    pol = TH.policy_map(errors, asof.isoformat())
    extra = {code: {'industry': ind_of.get(code), 'fin': fin.get(code),
                    'themes': TH.tag(code, rows.get(code) or {}, m, fin.get(code), ind_of.get(code), trends, pol, tc, asof.isoformat())}
             for code, m in metrics.items()}
    counts = {k: sum(1 for x in extra.values() if any(t['id'] == k for t in x['themes'])) for k in TH.THEMES}
    counts['any'] = sum(1 for x in extra.values() if x['themes'])
    return {'extra': extra, 'trends': trends, 'policy': pol, 'counts': counts, 'cfg': tc, 'sector_flows': None}


def pit_sector_stats(metrics, rows_i):
    '''= selection.sector_stats 去掉当前的行业资金榜（那是今天的数据）。'''
    by = {}
    for code, m in metrics.items():
        ind = (rows_i.get(code) or {}).get('industry')
        if ind and m.get('weekly_return_pct') is not None:
            by.setdefault(ind, []).append(m['weekly_return_pct'])
    med = {k: round(statistics.median(v), 2) for k, v in by.items() if len(v) >= 3}
    order = sorted(med, key=lambda k: -med[k])
    return {'median': med, 'rank': {k: i + 1 for i, k in enumerate(order)}, 'n': len(order), 'flow': {}}


# ---- S2b 候选 → 日K指标 → 过滤 → 信号卡
NO_HIST = '回测无历史口径（该数据只有当前值，用了会泄露未来）'


def build_cards(asof, uni, cfg, workdir):
    '''= selection.compute_signals 的时点版：日 K 只取 <= asof；信号卡不下钻（资金流 / 两融 / 公告 / 资料全部写「回测无历史口径」）。
    压缩状态写 workdir，不碰生产的信号压缩状态。返回结构同 compute_signals：{cards, rejected, metrics, sector, extra, theme_ctx}。'''
    from fw import selection as SEL
    sc = cfg.get('screen') or {}
    rows = {r['code']: r for r in uni['rows']}
    metrics, rejected = {}, []
    for code in rows:
        kr = clip(load_hist(code), asof)
        if len(kr) < int(sc.get('min_listing_days', 60)):
            rejected.append({'code': code, 'reason': f'asof 前日K不足 {len(kr)} 根'})
            continue
        m = SEL.kline_metrics(kr)
        if not m:
            rejected.append({'code': code, 'reason': '日K不足 25 根'})
            continue
        if sc.get('max_return_20d_pct') is not None and (m.get('return_4w_pct') or 0) > sc['max_return_20d_pct']:
            rejected.append({'code': code, 'reason': f"近 20 日涨幅 {m['return_4w_pct']}% > {sc['max_return_20d_pct']}%"})
            continue
        metrics[code] = m
    errs = []
    tctx = pit_apply(asof, metrics, rows, cfg, errs)
    extra = tctx.pop('extra')
    rows_i = {k: {**rows[k], 'industry': (extra.get(k) or {}).get('industry') or rows[k].get('industry')} for k in rows}
    sector = pit_sector_stats(metrics, rows_i)
    if tctx['cfg'].get('only_themed'):
        for code in [k for k in metrics if not extra[k]['themes']]:
            rejected.append({'code': code, 'reason': '四类选股线索均未命中'})
            metrics.pop(code)
    cards = {code: SEL.candidate_card(code, rows[code], m, asof.isoformat(), sector, None, extra.get(code)) for code, m in metrics.items()}
    # 资金流 / 公告 / 资料三类卡：把「未下钻」改成明确的「回测无历史口径」，避免模型误以为是还没取
    for cc in cards.values():
        for lid in ('select.fund_flow', 'select.event', 'select.horizon_fit'):
            lc = cc['lenses'].get(lid)
            if lc:
                lc['summary'] = NO_HIST
                lc['facts'] = {'drilled': False, 'backtest': True}
    os.makedirs(workdir, exist_ok=True)
    SEL._compress(cards, asof.isoformat(), os.path.join(workdir, 'compress_state.json'), write=False)
    tctx['errors'] = errs
    return {'cards': cards, 'rejected': rejected, 'metrics': metrics, 'sector': sector, 'extra': {k: extra[k] for k in metrics},
            'theme_ctx': tctx, 'kline': {'fetched': 0, 'from_cache': len(metrics), 'errors': 0}}


# ---- S3 模型阶段：复用 fw.agent.selection 的 screen / verdicts / final，临时补丁关闭泄露源（退出即还原，不改生产代码）
import contextlib

KLINE_LENSES = ('security.trend_6m', 'select.weekly_return', 'select.volatility', 'select.expected_return', 'select.weekly_turnover')
BT_NOTE = ('\n## 回测说明\n'
           '- 这是历史时点的选股：资金流 / 两融 / 公告 / 公司资料 / 分行业资金没有历史口径，写「回测无历史口径」的不要猜，也不因此扣分\n'
           '- 只能依据日 K、asof 时已披露的最新季报和线索标签判断；get_kline 是唯一可用的函数\n')
BT_3M_NOTE = ('\n## 回测口径：两仓都按 3 个月\n'
              '- 长线仓 core 与短线仓 trade 一样，horizon_months 一律 ≤ 3，expected_return_pct 都是 3 个月内的幅度；长线仓仍看业绩与估值，但预期收益只写 3 个月内可达的水平\n'
              '- 回测以 3 个月内最高价是否触及 expected_return_pct 判定达标，预期不要定得过高，也不要为了凑数 select\n')


def _fmt_bars(rows):
    return '\n'.join('{} o{} h{} l{} c{} v{}'.format(r['date'], r['open'], r['high'], r['low'], r['close'], r['volume']) for r in rows)


def _bt_get_kline(ctx, code, n=60):
    rows = clip(load_hist(code), dt.date.fromisoformat(str(ctx['trade_date'])[:10]))[-int(n):]
    if not rows:
        return f'{code} 没有回测日K缓存'
    hi, lo = max(r.get('high') or 0 for r in rows), min(r.get('low') or 1e18 for r in rows)
    return f'{code} 日K {len(rows)} 根（前复权）；区间最高 {hi:g} 最低 {lo:g}\n' + _fmt_bars(rows)


def _bt_registry():
    from fw.llm.functions import CODE_ARG, Fn
    return {'get_kline': Fn('get_kline', '补看更长日 K（回测缓存，只含 asof 及之前，n ≤ 250）', {
        'type': 'object', 'additionalProperties': False, 'required': ['code'],
        'properties': {'code': CODE_ARG, 'n': {'type': 'integer', 'minimum': 5, 'maximum': 250}}}, _bt_get_kline, 15, 9000)}


def _bt_raw_for(lens, code, trade_date):
    '''替换 analyzers.raw_for：日 K 只出回测缓存里 asof 之前的；公告 / 资料 / 资金流一律写无历史口径。'''
    if code and lens in KLINE_LENSES:
        rows = clip(load_hist(code), dt.date.fromisoformat(str(trade_date)[:10]))[-120:]
        return '日K（最近 120 根，前复权）：\n' + _fmt_bars(rows)
    return NO_HIST


@contextlib.contextmanager
def patched(extra_rules='', extra_line=None):
    '''临时补丁：函数目录只留回测版 get_kline；analyzer 原始明细改回测版；提示词去掉 asof 之后的案例和已关闭的函数；
    规则段追加回测说明和上一轮复盘补充的规则；extra_line(code) → 一行补充信号，追加在每只信号卡末尾。'''
    from fw.agent import analyzers as AZ
    from fw.agent import selection as AGS
    from fw.agent import tasks as TK
    from fw.llm import functions as FN
    from fw.signals import render as SR
    saved = {'runner': AGS.FunctionRunner, 'raw': AZ.raw_for, 'prompt': TK._prompt, 'rules': AGS._rules_md, 'cards': SR.cards_md}

    class BTRunner(FN.FunctionRunner):
        def __init__(self, task, ctx, registry=None):
            super().__init__(task, ctx, _bt_registry())

    def prompt(name):
        t = saved['prompt'](name)
        return (t.replace('（反面样本：9 月高位追入江化微，随后跌 37%）', '')
                .replace('、公告（read_announcement）、资料（read_profile）', ''))

    def rules(c):
        t = saved['rules'](c).replace('长线仓 core：6–12 个月兑现（horizon_months 6–12）', '长线仓 core：回测中同样按 3 个月兑现（horizon_months ≤ 3）')
        return t + BT_NOTE + BT_3M_NOTE + (extra_rules or '')

    def cards_md(cards):
        out = list(saved['cards'](cards))
        code = cards[0].get('code') if cards else None
        line = extra_line(code) if (extra_line and code) else None
        return out + ([line] if line else [])
    saved['validator'] = AGS._sel_validator

    def bt_validator(codes, evidence, caps):
        '''回测里长线仓也按 3 个月：去掉「长线仓兑现周期必须 6–12 个月」这一条反馈，其余校验不变。'''
        inner = saved['validator'](codes, evidence, caps)

        def validate(turn):
            vr = inner(turn)
            fb = [x for x in vr.feedback if '长线仓兑现周期必须' not in x]
            return AGS.VR(not fb, fb, vr.counts)
        return validate
    AGS.FunctionRunner, AZ.raw_for, TK._prompt, AGS._rules_md, SR.cards_md = BTRunner, _bt_raw_for, prompt, rules, cards_md
    AGS._sel_validator = bt_validator
    try:
        yield
    finally:
        AGS.FunctionRunner, AZ.raw_for, TK._prompt, AGS._rules_md, SR.cards_md = (
            saved['runner'], saved['raw'], saved['prompt'], saved['rules'], saved['cards'])
        AGS._sel_validator = saved['validator']


def run_round(asof, sig, cfg, tag, size=20, extra_rules='', extra_line=None):
    '''一轮完整选股（初筛 → 下钻 → 逐只结论 → 定稿），不写观察池 / 执行计划 / 通知。
    两仓额度、单只上限是占位值（只影响 plan_seed 校验，不影响选股与达标率）。返回 {picks, verdicts, stats}。'''
    from fw.agent import selection as AGS
    from fw.agent.tasks import _client
    from fw.llm import config as LC
    td = asof.isoformat()
    sel = cfg.get('selection') or {}
    half = size // 2
    c = {**cfg, 'selection': {**sel, 'watch_size': size, 'sleeve_slots': {'core': half, 'trade': size - half}}}
    client, factory = _client(LC.task_cfg('select_verdict')['model_ref'], None)
    run_id = 'bt-{}-{}'.format(asof.strftime('%Y%m%d'), tag)
    sleeves = {k: {'budget_yuan': 500000, 'value_yuan': 0, 'room_yuan': 500000} for k in ('core', 'trade')}
    caps = {k: 100000 for k in sleeves}
    rows = []
    with patched(extra_rules, extra_line):
        shared = AGS._shared_md(td, td, sleeves, sig['sector'], len(sig['cards']), sig.get('theme_ctx'))
        drill_v, watch_v = AGS.screen(factory, td, td, sig, shared, c, run_id, rows)
        dcodes = [v['code'] for v in drill_v]
        if not dcodes:
            raise AGS.SelectionFailed('初筛没有选出下钻标的')
        vs, an = AGS.verdicts(factory, td, sig, shared, c, dcodes, caps, run_id, rows)
        if not vs:
            raise AGS.SelectionFailed('逐只结论阶段没有产出')
        # 回测只从 select 结论里定稿：watch 没有 expected_return_pct，无法判定达标；不足的名额不凑数，分母仍是 size
        vs_sel = {k: v for k, v in vs.items() if v.get('decision') == 'select'}
        if not vs_sel:
            raise AGS.SelectionFailed('逐只结论里没有 select，无法定稿')
        fin = AGS.final(client, td, shared, c, vs_sel, sig, [], run_id, rows)
    picks = []
    for s in ('core', 'trade'):
        for rank, p in enumerate(fin.get(s) or [], 1):
            v, cc = vs[p['code']], sig['cards'].get(p['code']) or {}
            picks.append({'code': p['code'], 'name': cc.get('name') or v.get('name'), 'sleeve': s, 'rank': rank,
                          'reason': p.get('reason'), 'verdict': v, 'industry': cc.get('industry'), 'themes': cc.get('themes')})
    tot = {k: sum((r.get(k) or 0) for r in rows) for k in ('input_tokens', 'output_tokens', 'cost_usd')}
    return {'picks': picks, 'verdicts': vs, 'summary': fin.get('summary'),
            'stats': {'candidates': len(sig['cards']), 'drilled': len(dcodes), 'llm_calls': len(rows), **tot}}

# ---- S4 达标评估（只在这里读 asof 之后的日 K）
def _ret(x, base):
    return None if x is None or not base else round((x / base - 1) * 100, 2)


def evaluate(asof, picks, months, hit_mode, core_mode, size):
    '''入场价 = asof 收盘价；窗口 = asof 之后 months 个月。
    达标：touch_close 窗口内收盘价曾 >= 预期 / touch_high 最高价曾 >= 预期 / end 窗口末收盘 >= 预期。
    长线仓 core_mode=prorate 时预期按 min(1, months / horizon_months) 折算。数据缺失记未达标。达标率分母固定为 size。'''
    end = shift_months(asof, -months)
    rows = []
    for p in picks:
        full = load_hist(p['code'])
        base = clip(full, asof)
        fut = [r for r in after(full, asof) if r['date'][:10] <= end.isoformat()]
        v = p.get('verdict') or {}
        exp, hm = v.get('expected_return_pct'), v.get('horizon_months')
        adj = exp
        if exp is not None and p['sleeve'] == 'core' and core_mode == 'prorate' and hm:  # three_month / raw 不折算
            adj = round(exp * min(1.0, months / hm), 2)
        entry = base[-1]['close'] if base else None
        r = {'code': p['code'], 'name': p.get('name'), 'sleeve': p['sleeve'], 'industry': p.get('industry'),
             'themes': p.get('themes'), 'horizon_months': hm, 'expected_pct': exp, 'target_pct': adj,
             'entry': entry, 'bars': len(fut), 'hit': False, 'reason': p.get('reason')}
        if entry and fut and adj is not None:
            mx_c = max(x['close'] for x in fut)
            mx_h = max(x['high'] for x in fut)
            mn_l = min(x['low'] for x in fut)
            r.update(max_close_pct=_ret(mx_c, entry), max_high_pct=_ret(mx_h, entry), end_pct=_ret(fut[-1]['close'], entry),
                     min_low_pct=_ret(mn_l, entry), last_date=fut[-1]['date'][:10])
            got = {'touch_close': r['max_close_pct'], 'touch_high': r['max_high_pct'], 'end': r['end_pct']}[hit_mode]
            r['hit'] = got is not None and got >= adj
            r['complete'] = dt.date.fromisoformat(r['last_date']) >= end - dt.timedelta(days=5)
        else:
            r['note'] = '缺日K或缺预期收益，按未达标'
        rows.append(r)
    hits = sum(1 for r in rows if r['hit'])
    by = {}
    for s in ('core', 'trade'):
        xs = [r for r in rows if r['sleeve'] == s]
        by[s] = {'n': len(xs), 'hit': sum(r['hit'] for r in xs), 'rate': round(sum(r['hit'] for r in xs) / len(xs), 3) if xs else None}
    ends = [r['end_pct'] for r in rows if r.get('end_pct') is not None]
    bench = load_hist('sh000300')
    bf = [x for x in after(bench, asof) if x['date'][:10] <= end.isoformat()]
    bb = clip(bench, asof)
    return {'asof': asof.isoformat(), 'months': months, 'window_end': end.isoformat(), 'hit_mode': hit_mode, 'core_mode': core_mode,
            'size': size, 'picked': len(rows), 'hits': hits, 'hit_rate': round(hits / size, 3), 'by_sleeve': by,
            'avg_end_pct': round(sum(ends) / len(ends), 2) if ends else None,
            'bench_hs300_end_pct': _ret(bf[-1]['close'], bb[-1]['close']) if bf and bb else None,
            'incomplete': [r['code'] for r in rows if r.get('complete') is False], 'rows': rows}

# ---- S5 复盘：未达标的逐只给原因与缺失信号；补充信号只能从菜单里选（都能用 asof 前日K重算，重选时不泄露）
SIGNAL_MENU = {'rs60': '60日相对沪深300强弱(%)', 'ma20_slope': 'MA20近5日斜率(%)', 'dd20': '距近20日高点回撤(%)',
               'liq20': '近20日日均成交额(亿)', 'down_days20': '近20日单日跌超5%的天数', 'range_ratio': '近10日振幅/前60日振幅'}


def signal_values(asof, code, bench):
    rows = clip(load_hist(code), asof)
    cl = [r['close'] for r in rows if r.get('close')]
    if len(cl) < 70 or len(bench) < 65:
        return {}
    ma = lambda n, off=0: sum(cl[-n - off:len(cl) - off]) / n
    amp = lambda rs: sum((r['high'] - r['low']) / r['close'] for r in rs if r.get('close')) / len(rs)
    out = {'rs60': round((cl[-1] / cl[-61] - 1) * 100 - (bench[-1] / bench[-61] - 1) * 100, 1),
           'ma20_slope': round((ma(20) / ma(20, 5) - 1) * 100, 2), 'dd20': round((cl[-1] / max(cl[-20:]) - 1) * 100, 1),
           'liq20': round(sum(r['volume'] * 100 * r['close'] for r in rows[-20:]) / 20 / 1e8, 2),
           'down_days20': sum(1 for i in range(-20, 0) if cl[i - 1] and cl[i] / cl[i - 1] - 1 < -0.05)}
    base = amp(rows[-70:-10])
    out['range_ratio'] = round(amp(rows[-10:]) / base, 2) if base else None
    return out


def make_extra_line(asof, names):
    if not names:
        return None
    bench = [r['close'] for r in clip(load_hist('sh000300'), asof)]

    def line(code):
        v = signal_values(asof, code, bench)
        return ('- [补充信号] ' + '；'.join('{} {}'.format(SIGNAL_MENU[k], v.get(k)) for k in names if k in SIGNAL_MENU)) if v else None
    return line


REVIEW_SYS = ('你是选股复盘助手。输入是一批回测中未达到预期收益的入选股：选股时的理由、选股日(asof)可算的信号值、之后的走势。\n'
              '任务：1 逐只判断未达标的主因（如 追高 / 弱于大盘 / 趋势未确认 / 流动性差 / 波动超预期 / 预期定得过高 / 其他）；'
              '2 指出选股时缺失的信号；3 归纳通用规则。\n'
              '约束：extra_signals 只能从菜单里选；new_rules 必须是选股时点就能执行的通用规则，不得点名具体股票，不得引用 asof 之后的事实。\n'
              '只输出一个 JSON 对象：{"per_stock":[{"code":"","cause":"","missing_signals":[""]}],"extra_signals":["菜单键"],"new_rules":[""]}')


def review(asof, ev):
    '''对未达标的股票让模型复盘。返回 {per_stock, extra_signals, new_rules}；没有未达标则返回空。'''
    from fw.llm import config as LC
    from fw.llm.client import make_client
    from fw.llm.loop import extract_json
    miss = [r for r in ev['rows'] if not r['hit']]
    if not miss:
        return {'per_stock': [], 'extra_signals': [], 'new_rules': []}
    bench = [r['close'] for r in clip(load_hist('sh000300'), asof)]
    items = [{k: r.get(k) for k in ('code', 'name', 'sleeve', 'industry', 'themes', 'expected_pct', 'target_pct', 'reason', 'max_close_pct', 'end_pct', 'min_low_pct')}
             | {'signals_at_asof': signal_values(asof, r['code'], bench)} for r in miss]
    body = '回测窗口 {} 个月；未达标 {} 只。\n信号菜单：{}\n\n'.format(ev['months'] if 'months' in ev else '?', len(miss), json.dumps(SIGNAL_MENU, ensure_ascii=False))
    body += json.dumps(items, ensure_ascii=False)
    comp = make_client(LC.model_cfg('default')).complete(REVIEW_SYS, [{'role': 'user', 'content': body}])
    res = extract_json(comp.text)
    res['extra_signals'] = [k for k in res.get('extra_signals') or [] if k in SIGNAL_MENU]
    res['new_rules'] = [str(x)[:200] for x in res.get('new_rules') or []][:8]
    return res

# ---- S6 报告 + 主流程
def _write_json(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(obj, f, ensure_ascii=False, indent=1, default=str)


def render_report(asof, a, rounds, holdout=None):
    L = ['# 周度选股回测报告', '',
         '- 基准日 {}，验证窗口 {} 个月（至 {}）；每轮 {} 只；达标口径 `{}`，长线仓 `{}`'.format(
             asof, a.months, rounds[0]['eval']['window_end'], a.size, a.hit_mode, a.core_mode),
         '- 指标：达标率 = 达标只数 / {}'.format(a.size),
         '- 偏差说明：候选池来自当前快照（幸存者偏差）；市值 / PE 按价格比例折算；资金流、公告、资料、分行业资金无历史口径已关闭；',
         '  复盘看过 asof 之后的走势，补信号后的重选是**样本内**结果，样本外以 holdout 为准', '',
         '## 各轮达标率', '', '| 轮次 | 达标/{} | 达标率 | 达标/实际入选 | 长线仓 | 短线仓 | 平均期末收益 | 沪深300同期 |'.format(a.size), '|---|---|---|---|---|---|---|---|']
    for r in rounds + ([holdout] if holdout else []):
        e = r['eval']
        L.append('| {} | {}/{} | {:.0%} | {}/{} | {}/{} | {}/{} | {}% | {}% |'.format(
            r['tag'], e['hits'], e['size'], e['hit_rate'], e['hits'], e['picked'], e['by_sleeve']['core']['hit'], e['by_sleeve']['core']['n'],
            e['by_sleeve']['trade']['hit'], e['by_sleeve']['trade']['n'], e['avg_end_pct'], e['bench_hs300_end_pct']))
    for r in rounds + ([holdout] if holdout else []):
        e = r['eval']
        L += ['', '## {}（基准日 {}）'.format(r['tag'], e['asof']), '']
        if r.get('extra_signals') or r.get('extra_rules'):
            L.append('补充信号：{}；补充规则：{}'.format('、'.join(r.get('extra_signals') or []) or '无', ' / '.join(r.get('extra_rules') or []) or '无'))
            L.append('')
        L += ['| 代码 | 名称 | 仓 | 预期% | 目标% | 窗口最高价% | 窗口最高收盘% | 期末% | 最大回撤% | 达标 |', '|---|---|---|---|---|---|---|---|---|---|']
        for x in e['rows']:
            L.append('| {} | {} | {} | {} | {} | {} | {} | {} | {} | {} |'.format(
                x['code'], x.get('name'), x['sleeve'], x.get('expected_pct'), x.get('target_pct'), x.get('max_high_pct'), x.get('max_close_pct'),
                x.get('end_pct'), x.get('min_low_pct'), '✅' if x['hit'] else '❌'))
        if e['incomplete']:
            L.append('\n窗口数据不完整：{}'.format('、'.join(e['incomplete'])))
        rv = r.get('review')
        if rv and rv.get('per_stock'):
            L += ['', '### 未达标复盘', '']
            L += ['- {}：{}（缺失信号：{}）'.format(p.get('code'), p.get('cause'), '、'.join(p.get('missing_signals') or []) or '-') for p in rv['per_stock']]
            L += ['', '新增规则：'] + ['- ' + x for x in rv.get('new_rules') or []]
    return '\n'.join(L) + '\n'


def _one_round(asof, a, cfg, tag, workdir, extra_rules='', extra_signals=()):
    uni = pit_universe(asof, *snapshot_codes(a.limit), cfg)
    sig = build_cards(asof, uni, cfg, workdir)
    print('[{}] 候选 {} 只（过滤后），进入信号卡 {} 只'.format(tag, len(uni['rows']), len(sig['cards'])), flush=True)
    res = run_round(asof, sig, cfg, tag, a.size, extra_rules, make_extra_line(asof, list(extra_signals)))
    ev = evaluate(asof, res['picks'], a.months, a.hit_mode, a.core_mode, a.size)
    print('[{}] 达标 {}/{} = {:.0%}'.format(tag, ev['hits'], a.size, ev['hit_rate']), flush=True)
    return {'tag': tag, 'picks': res['picks'], 'summary': res.get('summary'), 'stats': res['stats'], 'eval': ev,
            'extra_signals': list(extra_signals), 'extra_rules': [x for x in extra_rules.split('\n- ') if x.strip()] if extra_rules else []}


def main(argv=None) -> int:
    from fw import selection as SEL
    a = parse_args(argv)
    today = dt.date.today()
    asof = dt.date.fromisoformat(a.asof) if a.asof else shift_months(today, a.months)
    out = a.out or os.path.join(ROOT, 'data', 'backtest', asof.isoformat())
    cfg = SEL.cfg()
    print(f'基准日 {asof}，验证窗口 {a.months} 个月，每轮 {a.size} 只，共 {a.rounds} 轮；达标口径 {a.hit_mode}，长线仓 {a.core_mode}')
    codes, _ = snapshot_codes(a.limit)
    st = ensure_hist(list(INDEXES) + codes)
    print('历史日K：新拉 {}，命中缓存 {}，失败 {}'.format(st['fetched'], st['cached'], len(st['errors'])))
    asof = trading_asof(asof)
    if a.fetch_only:
        return 0
    rounds, rules, sigs = [], '', []
    for i in range(1, a.rounds + 1):
        tag = '第{}轮'.format(i) + ('（现行逻辑）' if i == 1 else '（补充信号后）')
        r = _one_round(asof, a, cfg, tag, os.path.join(out, 'work'), rules, sigs)
        if i < a.rounds:
            rv = review(asof, r['eval'])
            r['review'] = rv
            sigs = list(dict.fromkeys(list(sigs) + rv.get('extra_signals', [])))
            rules = ''.join('\n- ' + x for x in list(dict.fromkeys(([x for x in rules.split('\n- ') if x.strip()]) + rv.get('new_rules', []))))
            if rules:
                rules = '\n## 复盘补充规则\n' + rules
        rounds.append(r)
        _write_json(os.path.join(out, 'rounds.json'), rounds)
    holdout = None
    if a.holdout_asof:
        h_asof = trading_asof(dt.date.fromisoformat(a.holdout_asof))
        holdout = _one_round(h_asof, a, cfg, '样本外 {}'.format(h_asof), os.path.join(out, 'work_holdout'), rules, sigs)
        holdout['tag'] = '样本外（{}，沿用最终补充信号 / 规则）'.format(h_asof)
    rp = os.path.join(out, 'report.md')
    os.makedirs(out, exist_ok=True)
    with open(rp, 'w', encoding='utf-8') as f:
        f.write(render_report(asof, a, rounds, holdout))
    print('最终达标率 {:.0%}，报告 {}'.format(rounds[-1]['eval']['hit_rate'], rp))
    return 0


if __name__ == '__main__':
    sys.exit(main())
