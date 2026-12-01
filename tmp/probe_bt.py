import sys, os, glob, json, collections, statistics
sys.path.insert(0, 'src')
fs = sorted(glob.glob('cache/kline/*.json'))
first, last, n, cover = collections.Counter(), collections.Counter(), [], 0
for f in fs:
    r = json.load(open(f, encoding='utf-8')).get('rows') or []
    if not r:
        continue
    n.append(len(r)); first[r[0]['date'][:7]] += 1; last[r[-1]['date']] += 1
    if r[0]['date'] <= '2026-03-01' and r[-1]['date'] >= '2026-11-27':
        cover += 1
print('files', len(fs), 'bars min/med/max', min(n), statistics.median(n), max(n))
print('first month', sorted(first.items())[:8])
print('last dates', last.most_common(4))
print('cover 2026-03..11', cover)
sample = json.load(open(fs[0], encoding='utf-8'))
print(fs[0], sample['rows'][0], sample['rows'][-1])
ev = json.load(open('data/config/policy_signals.json', encoding='utf-8')).get('events') or []
ds = sorted(e['date'] for e in ev)
print('policy events', len(ev), ds[:1], ds[-1:])
for p in ('2026-06-30', '2025-06-30', '2026-03-31', '2025-03-31'):
    print('fin', p, os.path.exists(f'cache/industry/fin_{p}.json'))
from fw.llm import config as LC
print('llm ready', LC.ready('default'))
print('announcement files', len(glob.glob('data/announcements/*.md')), 'profiles', len(glob.glob('profiles/*.md')))
