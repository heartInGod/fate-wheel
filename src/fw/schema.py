"""JSON Schema 加载与校验。

优先用 jsonschema（项目 .venv 里有）；系统 python3 没装时退回内置子集校验器
（type/required/properties/additionalProperties/items/enum/const/pattern/min/maxItems/maxLength/oneOf/anyOf/$ref），
保证旧解释器下也能跑测试，行为与 jsonschema 在这些关键字上一致。
"""
from __future__ import annotations

import json
import os
import re

from fw import common as C

SCHEMA_DIR = os.path.join(C.ROOT, "schemas")
_CACHE: dict[str, dict] = {}

try:  # pragma: no cover - 取决于解释器
    import jsonschema as _js
except ImportError:  # noqa: F401
    _js = None


class SchemaError(ValueError):
    def __init__(self, schema_id, errors):
        self.schema_id, self.errors = schema_id, errors
        super().__init__(f"{schema_id}: " + "；".join(errors[:5]) + (f"（共 {len(errors)} 处）" if len(errors) > 5 else ""))


def _file_of(schema_id: str) -> str:
    # 'fw/security_daily' / 'https://fw.local/security_daily' → schemas/security_daily.schema.json
    return os.path.join(SCHEMA_DIR, schema_id.rstrip("/").rsplit("/", 1)[-1] + ".schema.json")


def load(schema_id: str) -> dict:
    if schema_id not in _CACHE:
        with open(_file_of(schema_id), encoding="utf-8") as f:
            _CACHE[schema_id] = json.load(f)
    return _CACHE[schema_id]


def exists(schema_id: str) -> bool:
    return os.path.exists(_file_of(schema_id))


def errors(instance, schema_id: str | None = None, schema: dict | None = None) -> list[str]:
    schema = schema if schema is not None else load(schema_id)
    if _js is not None:
        registry = _registry()
        cls = _js.validators.validator_for(schema)
        if registry is not None:
            v = cls(schema, registry=registry)
        else:  # 旧版 jsonschema（无 referencing）：用 RefResolver + 预载 store
            store = {}
            for fn in os.listdir(SCHEMA_DIR):
                if fn.endswith(".schema.json"):
                    with open(os.path.join(SCHEMA_DIR, fn), encoding="utf-8") as f:
                        s = json.load(f)
                    if s.get("$id"):
                        store[s["$id"]] = s
            v = cls(schema, resolver=_js.RefResolver(base_uri=schema.get("$id", ""), referrer=schema, store=store))
        out = []
        for e in sorted(v.iter_errors(instance), key=lambda e: list(e.absolute_path)):
            loc = "/".join(str(p) for p in e.absolute_path) or "(根)"
            out.append(f"{loc}: {e.message[:200]}")
        return out
    return _Mini(schema).check(instance)


def validate(instance, schema_id: str | None = None, schema: dict | None = None):
    errs = errors(instance, schema_id, schema)
    if errs:
        raise SchemaError(schema_id or (schema or {}).get("$id", "?"), errs)


_REGISTRY = []


def _registry():
    """让 {"$ref": "fw/decision/v1"} 这类跨文件引用可解析（按 $id 注册 schemas/ 下全部文件）。"""
    if _REGISTRY:
        return _REGISTRY[0]
    try:
        from referencing import Registry, Resource
        from referencing.jsonschema import DRAFT202012
    except ImportError:
        return None
    res = []
    for fn in sorted(os.listdir(SCHEMA_DIR)):
        if fn.endswith(".schema.json"):
            with open(os.path.join(SCHEMA_DIR, fn), encoding="utf-8") as f:
                s = json.load(f)
            if s.get("$id"):
                res.append((s["$id"], Resource.from_contents(s, default_specification=DRAFT202012)))
    _REGISTRY.append(Registry().with_resources(res))
    return _REGISTRY[0]


# ---------------------------------------------------------------- 内置子集校验器

_TYPES = {"object": dict, "array": list, "string": str, "boolean": bool, "null": type(None)}


def _is_type(v, t):
    if t == "number":
        return isinstance(v, (int, float)) and not isinstance(v, bool)
    if t == "integer":
        return (isinstance(v, int) and not isinstance(v, bool)) or (isinstance(v, float) and v.is_integer())
    return isinstance(v, _TYPES[t])


class _Mini:
    def __init__(self, root):
        self.root = root

    def _resolve(self, ref):
        if ref.startswith("#/"):
            node = self.root
            for part in ref[2:].split("/"):
                node = node[part]
            return node
        sid = ref.rsplit("/v", 1)[0] if re.search(r"/v\d+$", ref) else ref
        return load(sid)

    def check(self, inst, sch=None, path="(根)"):
        sch = self.root if sch is None else sch
        out = []
        if "$ref" in sch:
            sub = self._resolve(sch["$ref"])
            out += (_Mini(sub) if not sch["$ref"].startswith("#") else self).check(inst, sub, path)
        t = sch.get("type")
        if t is not None:
            ts = t if isinstance(t, list) else [t]
            if not any(_is_type(inst, x) for x in ts):
                return out + [f"{path}: 类型应为 {t}"]
        if "const" in sch and inst != sch["const"]:
            out.append(f"{path}: 应为 {sch['const']!r}")
        if "enum" in sch and inst not in sch["enum"]:
            out.append(f"{path}: 不在枚举 {sch['enum']}")
        if isinstance(inst, str):
            if "pattern" in sch and not re.search(sch["pattern"], inst):
                out.append(f"{path}: 不匹配 {sch['pattern']}")
            if "maxLength" in sch and len(inst) > sch["maxLength"]:
                out.append(f"{path}: 长度超过 {sch['maxLength']}")
        if isinstance(inst, dict):
            for k in sch.get("required", []):
                if k not in inst:
                    out.append(f"{path}: 缺少字段 {k}")
            props = sch.get("properties", {})
            for k, v in inst.items():
                if k in props:
                    out += self.check(v, props[k], f"{path}/{k}" if path != "(根)" else k)
                elif sch.get("additionalProperties") is False:
                    out.append(f"{path}: 不允许的字段 {k}")
                elif isinstance(sch.get("additionalProperties"), dict):
                    out += self.check(v, sch["additionalProperties"], f"{path}/{k}")
        if isinstance(inst, list):
            if "minItems" in sch and len(inst) < sch["minItems"]:
                out.append(f"{path}: 至少 {sch['minItems']} 项")
            if "maxItems" in sch and len(inst) > sch["maxItems"]:
                out.append(f"{path}: 至多 {sch['maxItems']} 项")
            if isinstance(sch.get("items"), dict):
                for i, v in enumerate(inst):
                    out += self.check(v, sch["items"], f"{path}/{i}")
        for key in ("minimum", "maximum"):
            if key in sch and isinstance(inst, (int, float)) and not isinstance(inst, bool):
                if (key == "minimum" and inst < sch[key]) or (key == "maximum" and inst > sch[key]):
                    out.append(f"{path}: 超出{'下' if key == 'minimum' else '上'}限 {sch[key]}")
        if "oneOf" in sch:
            ok = [s for s in sch["oneOf"] if not self.check(inst, s, path)]
            if len(ok) != 1:
                best = min((self.check(inst, s, path) for s in sch["oneOf"]), key=len)
                out.append(f"{path}: 应恰好匹配 oneOf 中的一项（匹配 {len(ok)} 项）" + (f"：{best[0]}" if best else ""))
        if "not" in sch and not self.check(inst, sch["not"], path):
            out.append(f"{path}: 匹配了被禁止的结构（not）")
        if "anyOf" in sch and not any(not self.check(inst, s, path) for s in sch["anyOf"]):
            out.append(f"{path}: 不匹配 anyOf 中任何一项")
        return out
