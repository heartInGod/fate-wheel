"""每日数据包 data/daily/<交易日>/：JSON 信封 + schema 校验 + manifest + Markdown。

- write_json()：包一层信封（schema/as_of/generated_at/job_run_id/sources/errors/data），
  内层 data 按 schemas/<名>.schema.json 校验；不合格直接抛 SchemaError（不写坏文件）。
- manifest.json：每个数据集的路径、schema、sha256、状态、错误数、是否关键；用文件锁串行更新
  （同一 flow 里多个 task 可能在不同线程/进程同时落盘）。
- 缺失值写 null 并记 errors，不填估计值（由调用方保证；这里只负责记录）。
"""
from __future__ import annotations

import contextlib
import os

from fw import common as C
from fw import schema as SC

try:
    import fcntl
except ImportError:  # Windows 原生 Python：退化为无锁（只在 WSL/Linux 正式运行）
    fcntl = None

# 关键数据集：缺失或失败时 data_gate 拦截决策
CRITICAL = {"account", "securities", "core_state", "risk_state", "levels"}


def root(trade_date) -> str:
    return os.path.join(C.abspath(C.system_config()["daily_dir"]), C.norm_date(trade_date))


class DailyPack:
    def __init__(self, trade_date, job_run_id: str | None = None):
        self.trade_date = C.norm_date(trade_date)
        self.dir = root(self.trade_date)
        self.job_run_id = job_run_id
        os.makedirs(self.dir, exist_ok=True)

    # ------------------------------------------------------------ 路径
    def path(self, rel: str) -> str:
        return os.path.join(self.dir, rel)

    def exists(self, rel: str) -> bool:
        return os.path.exists(self.path(rel))

    # ------------------------------------------------------------ 写
    def envelope(self, schema_id, data, *, as_of=None, sources=(), errors=()) -> dict:
        errs = []
        for e in errors or []:
            if isinstance(e, dict):
                errs.append({"item": str(e.get("item", "-")), "error": str(e.get("error", "")), "at": e.get("at") or C.now().strftime("%H:%M:%S")})
            else:
                s = str(e)
                item, _, msg = s.partition(": ")
                errs.append({"item": item if msg else "-", "error": msg or s, "at": C.now().strftime("%H:%M:%S")})
        sid = schema_id if schema_id.startswith("fw/") else f"fw/{schema_id}"
        version = int(SC.load(sid).get("$id", "v1").rsplit("/v", 1)[-1]) if SC.exists(sid) else 1
        return {"schema": sid, "schema_version": version, "trade_date": self.trade_date,
                "as_of": as_of, "generated_at": C.iso(), "job_run_id": self.job_run_id,
                "sources": sorted(set(sources or [])), "errors": errs, "data": data}

    def write_json(self, rel, schema_id, data, *, name=None, as_of=None, sources=(), errors=(), critical=None,
                   status=None) -> dict:
        env = self.envelope(schema_id, data, as_of=as_of, sources=sources, errors=errors)
        SC.validate(env, "fw/envelope")
        if SC.exists(env["schema"]):
            SC.validate(data, env["schema"])
        p = self.path(rel)
        C.write_json_atomic(p, env)
        name = name or rel.rsplit(".", 1)[0]
        entry = {"name": name, "path": rel, "schema": env["schema"], "schema_version": env["schema_version"],
                 "as_of": as_of, "generated_at": env["generated_at"], "sha256": C.sha256_file(p),
                 "status": status or ("partial" if env["errors"] else "ok"), "error_count": len(env["errors"]),
                 "critical": bool(critical if critical is not None else name.split("/")[0] in CRITICAL),
                 "job_run_id": self.job_run_id}
        self.register(entry)
        return entry

    def write_md(self, rel, body, *, front=None, name=None, register=True) -> str:
        fm = {"trade_date": self.trade_date, "updated_at": C.iso(), **(front or {})}
        head = "---\n" + "\n".join(f"{k}: {_yaml_scalar(v)}" for k, v in fm.items()) + "\n---\n\n"
        p = self.path(rel)
        C.write_text_atomic(p, head + body.rstrip() + "\n")
        if register:
            self.register({"name": name or rel.rsplit(".", 1)[0], "path": rel, "schema": None, "schema_version": None,
                           "as_of": fm.get("as_of"), "generated_at": fm["updated_at"], "sha256": C.sha256_file(p),
                           "status": "ok", "error_count": 0, "critical": False, "job_run_id": self.job_run_id})
        return p

    def mark(self, name, status, note=None, critical=None, path=None):
        """登记一个没有文件或失败的数据集（missing/failed/skipped）。"""
        self.register({"name": name, "path": path or "", "schema": None, "schema_version": None, "as_of": None,
                       "generated_at": C.iso(), "sha256": None, "status": status, "error_count": 0 if status == "skipped" else 1,
                       "critical": bool(critical if critical is not None else name.split("/")[0] in CRITICAL),
                       "job_run_id": self.job_run_id, "note": note})

    # ------------------------------------------------------------ 读
    def read(self, rel, default=None, envelope=False):
        env = C.load_json(self.path(rel))
        if env is None:
            return default
        return env if envelope else env.get("data")

    def read_md(self, rel, default=""):
        try:
            with open(self.path(rel), encoding="utf-8") as f:
                text = f.read()
        except OSError:
            return default
        if text.startswith("---\n"):
            end = text.find("\n---\n", 4)
            if end > 0:
                return text[end + 5:].lstrip("\n")
        return text

    # ------------------------------------------------------------ manifest
    @contextlib.contextmanager
    def _lock(self):
        lp = self.path(".manifest.lock")
        with open(lp, "a+") as f:
            if fcntl:
                fcntl.flock(f, fcntl.LOCK_EX)
            try:
                yield
            finally:
                if fcntl:
                    fcntl.flock(f, fcntl.LOCK_UN)

    def manifest(self) -> dict:
        return C.load_json(self.path("manifest.json")) or {"trade_date": self.trade_date, "updated_at": C.iso(),
                                                           "ready": None, "gate": None, "datasets": {}}

    def register(self, entry: dict):
        with self._lock():
            m = self.manifest()
            m["datasets"][entry["name"]] = entry
            m["updated_at"] = C.iso()
            SC.validate(m, "fw/manifest")
            C.write_json_atomic(self.path("manifest.json"), m)
        try:  # 镜像进 fw.db（失败不影响落盘）
            from fw.store import db, records
            with db.session() as conn:
                records.upsert_dataset(conn, self.trade_date, entry, self.job_run_id)
        except Exception:  # noqa: BLE001
            pass

    def set_gate(self, ready: bool, gate: dict):
        with self._lock():
            m = self.manifest()
            m["ready"], m["gate"], m["updated_at"] = ready, gate, C.iso()
            C.write_json_atomic(self.path("manifest.json"), m)

    def status_of(self, name) -> str:
        return (self.manifest()["datasets"].get(name) or {}).get("status", "missing")


def _yaml_scalar(v):
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return str(v)
    if isinstance(v, (list, dict)):
        return C.dumps(v, None)
    s = str(v).replace("\n", " ")
    return '"' + s.replace('"', '\\"') + '"' if any(ch in s for ch in ":#[]{}\"'") else s
