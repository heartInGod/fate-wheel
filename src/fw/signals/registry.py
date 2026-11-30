"""信号注册表：signals/registry.json。"""
from __future__ import annotations

import os

from fw import common as C

REGISTRY_PATH = os.path.join(C.ROOT, "signals", "registry.json")
SCOPES = ("market", "security", "select")


class RegistryError(ValueError):
    pass


def load(path: str | None = None) -> dict:
    doc = C.load_json(path or REGISTRY_PATH)
    if not doc or not isinstance(doc.get("signals"), list):
        raise RegistryError(f"信号注册表不可用：{path or REGISTRY_PATH}")
    seen = set()
    for s in doc["signals"]:
        sid = s.get("id") or ""
        scope = sid.split(".", 1)[0]
        if scope not in SCOPES or s.get("scope") != scope:
            raise RegistryError(f"{sid}: id 前缀必须是 {SCOPES} 之一且与 scope 一致")
        if sid in seen:
            raise RegistryError(f"{sid}: 重复登记")
        seen.add(sid)
        if not s.get("cadence"):
            raise RegistryError(f"{sid}: 缺少 cadence")
    return doc


def entries(cadence: str, scope: str | None = None, path: str | None = None) -> list[dict]:
    """某个运行（premarket / intraday / select）启用的 lens。"""
    return [s for s in load(path)["signals"] if s.get("enabled", True) and cadence in s["cadence"]
            and (scope is None or s["scope"] == scope)]


def by_id(path: str | None = None) -> dict:
    return {s["id"]: s for s in load(path)["signals"]}


def version(path: str | None = None) -> int:
    return int(load(path).get("version") or 1)


def analyzer_path(entry: dict) -> str | None:
    p = entry.get("analyzer")
    return os.path.join(C.ROOT, p) if p else None
