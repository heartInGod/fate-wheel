import json, os, sys, collections
sys.path.insert(0, "src")
from fw import webapp
keys = collections.Counter()
paths = collections.OrderedDict()
jsonish = collections.Counter()
def isobj(v): return isinstance(v, dict)
def walk(v, p, name):
    if isinstance(v, dict):
        for k, x in v.items():
            if k.startswith("_") and isinstance(x, str):
                continue
            keys[k] += 1
            walk(x, p + [k], name)
    elif isinstance(v, list):
        if v and any(isinstance(x, (dict, list)) for x in v):
            jsonish[f"{name}:{'.'.join(p)}"] += 1
            if all(isinstance(x, dict) for x in v):
                for x in v[:3]:
                    walk(x, p + ["[]"], name)
for c in webapp.CONFIGS:
    p = os.path.join(webapp.C.ROOT, c["path"])
    try:
        d = json.load(open(p, encoding="utf-8"))
    except Exception as e:
        print("ERR", c["name"], e); continue
    n0 = len(keys)
    walk(d, [], c["name"])
    print(f"{c['group']:8s} {c['name']:16s} {os.path.getsize(p):7d}B  top={list(d)[:12]}")
print("unique keys", len(keys))
print("list-of-structs:", dict(jsonish))
print(sorted(keys))
