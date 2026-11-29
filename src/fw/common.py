"""公共工具：路径、时区时间、原子写、哈希、系统配置。

只用标准库，系统 python3（3.10）与项目 .venv（3.12）都能导入。
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import tempfile

# 项目根：src/fw/common.py 上溯三级。data/、logs/、cache/、config/ 都相对它
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SRC = os.path.join(ROOT, "src")

try:
    from zoneinfo import ZoneInfo
    TZ = ZoneInfo("Asia/Shanghai")
except Exception:  # noqa: BLE001  极简环境没有 tz 数据库时退化为固定 +08:00
    TZ = dt.timezone(dt.timedelta(hours=8), "CST")

CONFIG_DIR = os.path.join(ROOT, "config")
SYSTEM_CONFIG = os.path.join(CONFIG_DIR, "system.json")

SYSTEM_DEFAULTS = {
    # shadow：新系统全流程运行，但业务日志写 data/shadow/、通知只记录不发送、不改旧系统任何文件
    # live：正式运行（P7 切换后）
    "mode": "shadow",
    # 台账真源：csv（影子期，人工继续维护 CSV，fw.db 每天从 CSV 同步）| sqlite（切换后）
    "ledger_source": "csv",
    "shadow_dir": "data/shadow",
    "daily_dir": "data/daily",
    "db_path": "data/fw.db",
    "backup_keep_days": 30,
    "prefect_api": "http://127.0.0.1:4200/api",
    "deadlines": {"premarket": "10:00", "intraday_grace_min": 5, "close": "06:00+1", "weekly": "06:00+1",
                  "maintenance": "23:59"},
    "decide_not_before": "08:45",
    "research": {"enabled": True, "max_questions": 5, "mcode_bin": "~/.minimax-code/bin/mcode",
                 "timeout": "5m", "max_steps": 12, "run_as_user": ""},
}


def _merge(base, override):
    out = dict(base)
    for k, v in (override or {}).items():
        out[k] = _merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def system_config(path: str | None = None) -> dict:
    path = path or os.environ.get("FW_SYSTEM_CONFIG") or SYSTEM_CONFIG
    return _merge(SYSTEM_DEFAULTS, load_json(path, {}))


def is_shadow() -> bool:
    return system_config().get("mode", "shadow") != "live"


def abspath(rel: str) -> str:
    rel = os.path.expanduser(rel)
    return rel if os.path.isabs(rel) else os.path.join(ROOT, rel)


def relpath(path: str) -> str:
    try:
        return os.path.relpath(path, ROOT)
    except ValueError:
        return path


def now() -> dt.datetime:
    return dt.datetime.now(TZ)


def iso(t: dt.datetime | None = None) -> str:
    return (t or now()).isoformat(timespec="seconds")


def today_str(t: dt.datetime | None = None) -> str:
    return (t or now()).strftime("%Y-%m-%d")


def norm_date(d) -> str:
    """'20261127' / '2026-11-27' / date → '2026-11-27'。"""
    if isinstance(d, (dt.date, dt.datetime)):
        return d.strftime("%Y-%m-%d")
    s = str(d).strip()
    if len(s) == 8 and s.isdigit():
        return f"{s[:4]}-{s[4:6]}-{s[6:]}"
    return s[:10]


def compact_date(d) -> str:
    return norm_date(d).replace("-", "")


def load_json(path: str, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError):
        return default


def dumps(obj, indent=1) -> str:
    return json.dumps(obj, ensure_ascii=False, indent=indent, default=str)


def jsonable(obj):
    """把 date/set/tuple 等转成 JSON 原生类型（经一次序列化往返），用于落盘前 schema 校验。"""
    return json.loads(json.dumps(obj, ensure_ascii=False, default=str))


load_json_text = jsonable


def write_text_atomic(path: str, text: str) -> str:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=os.path.dirname(os.path.abspath(path)))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return path


def write_json_atomic(path: str, obj, indent=1) -> str:
    return write_text_atomic(path, dumps(obj, indent))


def append_text(path: str, text: str) -> str:
    """只追加（业务日志约定：不改已有内容）。"""
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(text)
    return path


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sha256_file(path: str) -> str | None:
    try:
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(65536), b""):
                h.update(chunk)
        return h.hexdigest()
    except OSError:
        return None


def to_float(v):
    try:
        if v is None or v == "":
            return None
        return float(str(v).replace(",", "").replace("%", "").strip())
    except (TypeError, ValueError):
        return None
