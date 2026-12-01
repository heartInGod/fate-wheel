import sys, datetime as dt
sys.path.insert(0, 'script')
sys.path.insert(0, 'src')
import backtest_selection as b
from fw import selection as SEL

cfg = SEL.cfg()
codes, snap = b.snapshot_codes(150)
print('codes', len(codes))
st = b.ensure_hist(list(b.INDEXES) + codes)
print('hist', st['fetched'], st['cached'], len(st['errors']))
asof = b.trading_asof(b.shift_months(dt.date.today(), 3))
print('asof', asof)
uni = b.pit_universe(asof, codes, snap, cfg)
print('universe rows', len(uni['rows']), 'rejected', len(uni['rejected']))
sig = b.build_cards(asof, uni, cfg, 'tmp/bt_work')
print('cards', len(sig['cards']), 'rejected', len(sig['rejected']))
print('theme counts', sig['theme_ctx'].get('counts'), 'errors', sig['theme_ctx'].get('errors'))
print('strong industries', (sig['theme_ctx'].get('trends') or {}).get('strong'))
k = next(iter(sig['cards']))
print('sample', k, sig['cards'][k]['lenses']['select.fund_flow']['summary'][:40])
picks = []
for i, c in enumerate(list(sig['cards'])[:6]):
    picks.append({'code': c, 'name': sig['cards'][c]['name'], 'sleeve': 'core' if i % 2 else 'trade',
                  'industry': sig['cards'][c].get('industry'), 'themes': sig['cards'][c].get('themes'), 'reason': 'x',
                  'verdict': {'expected_return_pct': 10 + 5 * i, 'horizon_months': 9 if i % 2 else 3}})
ev = b.evaluate(asof, picks, 3, 'touch_close', 'prorate', 20)
print('eval hits', ev['hits'], 'rate', ev['hit_rate'], 'by_sleeve', ev['by_sleeve'], 'bench', ev['bench_hs300_end_pct'])
for r in ev['rows']:
    print(r['code'], r['sleeve'], r['target_pct'], r.get('max_close_pct'), r.get('end_pct'), r['hit'], r.get('complete'))
bench = [r['close'] for r in b.clip(b.load_hist('sh000300'), asof)]
print('signals', b.signal_values(asof, picks[0]['code'], bench))
print('extra_line', b.make_extra_line(asof, ['rs60', 'dd20'])(picks[0]['code']))
