"""用法：python3 setup/llm_from_mcode.py
从 MiniMax Code 配置一次性复制 mafia-anthropic 到 ~/.config/fate-wheel/env（600）。不打印 Key。"""
import os, re, stat, sys
import yaml

SRC = "/mnt/c/Users/z7657/.minimax/config.yaml"
DST = os.path.expanduser("~/.config/fate-wheel/env")
cfg = yaml.safe_load(open(SRC, encoding="utf-8"))
p = ((cfg.get("custom_provider") or {}).get("mafia-anthropic")) or {}
o = p.get("options") or {}
key, base = o.get("apiKey") or "", o.get("baseURL") or ""
hdr = o.get("headers") or {}
models = list((p.get("models") or {}).keys())
assert p.get("api") == "anthropic-messages", p.get("api")
assert key and base, "缺少 apiKey/baseURL"
if not re.fullmatch(r"[A-Za-z0-9._\-]+", key):
    sys.exit("Key 含特殊字符（空白/引号/$ 等），systemd EnvironmentFile 可能解析出错，放弃写入")
main = "claude-opus-5-5" if "claude-opus-5-5" in models else models[0]
fb = "claude-sonnet-5-5" if "claude-sonnet-5-5" in models else main
hs = ";".join(f"{k}: {v}" for k, v in hdr.items())
lines = [
    "# fate-wheel LLM 配置（从 MiniMax Code 的 custom_provider.mafia-anthropic 一次性复制；MCode 里换 Key 后需重新复制）",
    f"FW_LLM_BASE_URL={base}",
    f"FW_LLM_MODEL={main}",
    f"FW_LLM_API_KEY={key}",
    f"FW_LLM_HEADERS={hs}",
    "# 备用：同一 provider 的 sonnet（Prefect 重试 decide 时切换）",
    "FW_LLM_FALLBACK_PROVIDER=anthropic",
    f"FW_LLM_FALLBACK_BASE_URL={base}",
    f"FW_LLM_FALLBACK_MODEL={fb}",
    f"FW_LLM_FALLBACK_KEY={key}",
    f"FW_LLM_FALLBACK_HEADERS={hs}",
]
os.makedirs(os.path.dirname(DST), exist_ok=True)
fd = os.open(DST, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
with os.fdopen(fd, "w", encoding="utf-8") as f:
    f.write("\n".join(lines) + "\n")
os.chmod(DST, 0o600)
print(f"written {DST} mode={oct(stat.S_IMODE(os.stat(DST).st_mode))}")
print(f"base_url={base} model={main} fallback={fb} key_len={len(key)} headers={list(hdr)}")
