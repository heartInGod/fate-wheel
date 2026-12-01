import sys
sys.path.insert(0, 'script')
sys.path.insert(0, 'src')
import backtest_selection as b
from fw import selection as SEL
from fw.agent import selection as AGS

v = {'code': '600519', 'decision': 'select', 'sleeve': 'core', 'horizon_months': 3, 'expected_return_pct': 10,
     'entry_zone': [1, 2], 'confidence': 'medium', 'reason': 'x', 'evidence': ['sleeve.core']}
turn = {'verdicts': [v]}
args = (['600519'], {'sleeve.core', 'sleeve.trade'}, {'core': 100000, 'trade': 100000})
orig = AGS._sel_validator
r0 = AGS._sel_validator(*args)(turn)
print('outside patch accepted', r0.accepted, r0.feedback)
cfg = SEL.cfg()
with b.patched():
    r1 = AGS._sel_validator(*args)(turn)
    print('inside patch accepted', r1.accepted, r1.feedback)
    t = AGS._rules_md(cfg)
    print('rules replaced', '回测中同样按 3 个月兑现' in t, '6–12 个月兑现（horizon_months 6–12）' in t)
    print('3m note present', '回测口径：两仓都按 3 个月' in t)
print('restored', AGS._sel_validator is orig)
v2 = dict(v, horizon_months=2, sleeve='trade')
with b.patched():
    r2 = AGS._sel_validator(*args)({'verdicts': [dict(v, horizon_months=5, sleeve='trade')]})
    print('trade 5 months still rejected', not r2.accepted, r2.feedback)
