"""LLM 配置：config/llm.json + 环境变量（~/.config/fate-wheel/env 自动加载，不覆盖已有变量）。"""
from __future__ import annotations

import os

from fw import common as C

LLM_CONFIG = os.path.join(C.CONFIG_DIR, "llm.json")
ENV_FILE = os.path.expanduser(os.environ.get("FW_ENV_FILE", "~/.config/fate-wheel/env"))


def load_env_file(path: str = ENV_FILE) -> list[str]:
    """读 KEY=VALUE（支持 export 前缀、引号、# 注释）；只设置当前进程里还没有的变量。返回加载的键名。"""
    loaded = []
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                if line.startswith("export "):
                    line = line[7:]
                k, v = line.split("=", 1)
                k, v = k.strip(), v.strip().strip('"').strip("'")
                if k and k not in os.environ:
                    os.environ[k] = v
                    loaded.append(k)
    except OSError:
        pass
    return loaded


def config() -> dict:
    load_env_file()
    return C.load_json(os.environ.get("FW_LLM_CONFIG") or LLM_CONFIG, {}) or {}


def model_cfg(ref: str = "default") -> dict:
    cfg = config()
    m = dict(cfg.get(ref) or {})
    out = {k: v for k, v in m.items() if not k.endswith("_env")}
    for key in ("provider", "base_url", "model", "api_key", "proxy", "codex_home"):
        env = m.get(f"{key}_env")
        if env and os.environ.get(env):
            out[key] = os.environ[env]
    henv = m.get("headers_env")
    if henv and os.environ.get(henv):
        out["headers"] = {**(out.get("headers") or {}), **parse_headers(os.environ[henv])}
    out["ref"] = ref
    return out


def parse_headers(s: str) -> dict:
    """额外请求头：`Name: value;Name2: value2`（不用 JSON：systemd EnvironmentFile 会剥掉双引号）；也接受 JSON 对象。"""
    s = (s or "").strip()
    if s.startswith("{"):
        import json
        try:
            return {str(k): str(v) for k, v in json.loads(s).items()}
        except ValueError:
            pass
    out = {}
    for part in s.split(";"):
        if ":" in part:
            k, v = part.split(":", 1)
            if k.strip():
                out[k.strip()] = v.strip()
    return out


def task_cfg(task: str) -> dict:
    cfg = config()
    t = dict((cfg.get("tasks") or {}).get(task) or {})
    t.setdefault("model_ref", "default")
    t.setdefault("max_steps", 20)
    t.setdefault("max_seconds", 900)
    return t


def budget() -> dict:
    b = {"daily_usd": 10, "per_call_input_tokens": 120000, "per_decision_tokens": 1200000}
    b.update(config().get("budget") or {})
    return b


def pricing() -> dict:
    return config().get("pricing_usd_per_mtok") or {}


def failover_cfg() -> dict:
    """调用级兜底：chain[0] 是主模型，网络类错误时依次换后面的 ref（见 fw/llm/failover.py）。"""
    return config().get("failover") or {}


def ready(ref: str = "default") -> tuple[bool, str]:
    m = model_cfg(ref)
    if not m.get("provider") and not m.get("base_url"):
        return False, f"llm.json 里没有 {ref} 配置"
    if (m.get("provider") or "").lower() == "codex_sub":
        home = os.path.expanduser(m.get("codex_home") or "~/.codex")
        try:
            import openai_codex  # noqa: F401
        except ImportError:
            return False, f"{ref}（codex_sub）未安装 openai-codex（项目目录运行 uv sync）"
        if not os.path.exists(os.path.join(home, "auth.json")):
            return False, f"{ref}（codex_sub）未登录：{home}/auth.json 不存在（WSL 里运行 codex login --device-auth；codex 命令由 setup/install.sh 链到 ~/.local/bin）"
        return True, f"codex_sub {m.get('model') or 'codex-default'}" + ("（代理）" if m.get("proxy") else "（无代理）")
    miss = [k for k in ("base_url", "model", "api_key") if not m.get(k)]
    if miss:
        return False, f"{ref} 缺少 {'/'.join(miss)}（在 {ENV_FILE} 配置 FW_LLM_BASE_URL / FW_LLM_MODEL / FW_LLM_API_KEY）"
    return True, f"{m.get('provider')} {m.get('model')}"
