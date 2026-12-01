import sys
sys.path.insert(0, 'script')
sys.path.insert(0, 'src')
import backtest_selection as b

r = b.ensure_hist(['sh000001', 'sh000300', '600519'])
print(r)
for c in ('600519', 'sh000001', 'sh000300'):
    rows = b.load_hist(c)
    if rows:
        print(c, len(rows), rows[0]['date'], rows[-1]['date'])
    else:
        print(c, 'no rows')
import datetime as dt
asof = b.shift_months(dt.date.today(), 3)
print('asof', asof, 'trading asof', b.trading_asof(asof))
rows = b.load_hist('600519')
print('before asof', len(b.clip(rows, asof)), 'after asof', len(b.after(rows, asof)))
