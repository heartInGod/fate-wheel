import json, os, re, sys, collections
sys.path.insert(0, "src")
from fw import webapp

seen = collections.OrderedDict()   # key -> (cfg, path, sample, note)
def short(v):
    s = json.dumps(v, ensure_ascii=False)
    return s if len(s) <= 50 else s[:47] + "..."
def walk(v, p, name, notes):
    if isinstance(v, dict):
        nn = {k: x for k, x in v.items() if k.startswith("_") and isinstance(x, str)}
        for k, x in v.items():
            if k in nn:
                continue
            if re.search(r"[\u4e00-\u9fff]", k) or re.fullmatch(r"[0-9.A-Za-z]{6,9}", k) and re.search(r"\d{6}", k):
                walk(x, p + ["*"], name, nn)
                continue
            if k not in seen:
                note = nn.get("_" + k) or nn.get("_说明", "")
                seen[k] = (name, ".".join(p + [k]), short(x) if not isinstance(x, (dict, list)) or len(short(x)) < 40 else type(x).__name__, note[:60])
            walk(x, p + [k], name, nn)
    elif isinstance(v, list):
        for x in v[:5]:
            if isinstance(x, dict):
                walk(x, p + ["[]"], name, notes)

for c in webapp.CONFIGS:
    d = json.load(open(os.path.join(webapp.C.ROOT, c["path"]), encoding="utf-8"))
    walk(d, [], c["name"], {})
cur = None
for k, (n, p, s, note) in seen.items():
    if n != cur:
        print(f"\n## {n}"); cur = n
    print(f"{k}\t{p}\t{s}\t{note}")
print("\nTOTAL", len(seen))
