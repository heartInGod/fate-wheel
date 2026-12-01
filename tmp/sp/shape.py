import json, sys
def shape(v, d=0):
    if isinstance(v, dict):
        return {k: shape(x, d + 1) for k, x in v.items()}
    if isinstance(v, list):
        return [shape(v[0], d + 1)] if v else []
    return type(v).__name__
print(json.dumps(shape(json.load(open("config/notify.json", encoding="utf-8"))), ensure_ascii=False, indent=1))
