"""模型 provider：Anthropic Messages API / OpenAI 兼容 chat.completions / codex_sub（GPT 兜底，见 codex.py）/ 回放（离线测试）。

- 只发文本消息，**不传 tools 参数**：模型的每步输出都是 fw/turn JSON，由系统解析。
- 网络错误、429、5xx 在这里退避重试（不计入决策步数）；4xx 其余直接抛。
- HTTP 用标准库 urllib（与 _http.py、notify.py 风格一致）。
"""
from __future__ import annotations

import json
import random
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field


class LLMError(RuntimeError):
    """retryable=True 表示网络类故障（网络错误 / 超时 / 408 / 409 / 429 / 5xx）：本模型内退避重试，用尽后由 failover 换后备模型。"""

    def __init__(self, msg, status=None, retryable=False, kind=None):
        super().__init__(msg)
        self.status, self.retryable = status, retryable
        self.kind = kind or ("network" if retryable else "http")


@dataclass
class Completion:
    text: str
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    latency_ms: int = 0
    stop_reason: str | None = None
    model: str | None = None
    raw: dict = field(default_factory=dict)


def _post(url, headers, body, timeout):
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers={"content-type": "application/json", **headers}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        try:
            detail = e.read().decode("utf-8", "replace")[:500]
        except Exception:  # noqa: BLE001
            detail = ""
        raise LLMError(f"HTTP {e.code}: {detail}", status=e.code, retryable=e.code in (408, 409, 429) or e.code >= 500) from None
    except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
        raise LLMError(f"网络错误：{e}", retryable=True) from None
    except json.JSONDecodeError as e:
        raise LLMError(f"响应不是 JSON：{e}", retryable=True) from None


class BaseClient:
    provider = "base"

    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.model = cfg.get("model")

    def complete(self, system: str, messages: list[dict], max_tokens=None, cache_prefix_messages: int = 1) -> Completion:
        retries = int(self.cfg.get("max_retries", 3))
        last = None
        for attempt in range(retries + 1):
            t0 = time.time()
            try:
                c = self._complete(system, messages, max_tokens or int(self.cfg.get("max_output_tokens", 8000)),
                                   cache_prefix_messages)
                c.latency_ms = int((time.time() - t0) * 1000)
                return c
            except LLMError as e:
                last = e
                if not e.retryable or attempt >= retries:
                    raise
                time.sleep(min(60, 2 ** attempt * 3) + random.random())
        raise last  # pragma: no cover

    def _complete(self, system, messages, max_tokens, cache_prefix_messages) -> Completion:
        raise NotImplementedError


class AnthropicClient(BaseClient):
    provider = "anthropic"

    def _url(self):
        base = (self.cfg.get("base_url") or "").rstrip("/")
        if base.endswith("/messages"):
            return base
        return base + ("/messages" if base.endswith("/v1") else "/v1/messages")

    def _complete(self, system, messages, max_tokens, cache_prefix_messages):
        cache = bool(self.cfg.get("prompt_cache", True))
        sys_blocks = [{"type": "text", "text": system, **({"cache_control": {"type": "ephemeral"}} if cache else {})}]
        msgs = []
        for i, m in enumerate(messages):
            content = [{"type": "text", "text": m["content"]}]
            if cache and i == cache_prefix_messages - 1:
                content[0]["cache_control"] = {"type": "ephemeral"}
            msgs.append({"role": m["role"], "content": content})
        prefill = bool(self.cfg.get("prefill_json"))
        if prefill:
            msgs.append({"role": "assistant", "content": [{"type": "text", "text": "{"}]})
        body = {"model": self.model, "max_tokens": max_tokens, "system": sys_blocks, "messages": msgs}
        if self.cfg.get("temperature") is not None:
            body["temperature"] = self.cfg["temperature"]
        key = self.cfg.get("api_key") or ""
        headers = {"x-api-key": key, "authorization": f"Bearer {key}",
                   "anthropic-version": self.cfg.get("anthropic_version", "2023-06-01"),
                   **(self.cfg.get("headers") or {})}
        r = _post(self._url(), headers, body, float(self.cfg.get("timeout_s", 180)))
        text = "".join(b.get("text", "") for b in r.get("content") or [] if b.get("type") == "text")
        if prefill:
            text = "{" + text
        u = r.get("usage") or {}
        # Anthropic 的 input_tokens 不含缓存部分；统一成「总输入 = 未缓存 + 缓存读 + 缓存写」，与 OpenAI 口径一致
        total_in = (u.get("input_tokens") or 0) + (u.get("cache_read_input_tokens") or 0) + (u.get("cache_creation_input_tokens") or 0)
        return Completion(text=text, input_tokens=total_in, output_tokens=u.get("output_tokens") or 0,
                          cache_read_tokens=u.get("cache_read_input_tokens") or 0,
                          cache_write_tokens=u.get("cache_creation_input_tokens") or 0,
                          stop_reason=r.get("stop_reason"), model=r.get("model") or self.model, raw={"id": r.get("id")})


class OpenAICompatClient(BaseClient):
    provider = "openai_compat"

    def _url(self):
        base = (self.cfg.get("base_url") or "").rstrip("/")
        if base.endswith("/chat/completions"):
            return base
        return base + ("/chat/completions" if base.endswith("/v1") else "/v1/chat/completions")

    def _complete(self, system, messages, max_tokens, cache_prefix_messages):
        body = {"model": self.model, "max_tokens": max_tokens,
                "messages": [{"role": "system", "content": system}] + [{"role": m["role"], "content": m["content"]} for m in messages],
                "response_format": {"type": "json_object"}}
        if self.cfg.get("temperature") is not None:
            body["temperature"] = self.cfg["temperature"]
        r = _post(self._url(), {"authorization": f"Bearer {self.cfg.get('api_key') or ''}", **(self.cfg.get("headers") or {})},
                  body, float(self.cfg.get("timeout_s", 180)))
        ch = (r.get("choices") or [{}])[0]
        u = r.get("usage") or {}
        return Completion(text=(ch.get("message") or {}).get("content") or "", input_tokens=u.get("prompt_tokens") or 0,
                          output_tokens=u.get("completion_tokens") or 0,
                          cache_read_tokens=((u.get("prompt_tokens_details") or {}).get("cached_tokens") or 0),
                          stop_reason=ch.get("finish_reason"), model=r.get("model") or self.model, raw={"id": r.get("id")})


class ReplayClient(BaseClient):
    """离线测试 / 回放：按顺序返回预置输出；元素为 str（模型文本）或 callable(system, messages) -> str。"""
    provider = "replay"

    def __init__(self, outputs, model="replay"):
        super().__init__({"model": model, "max_retries": 0})
        self.outputs = list(outputs)
        self.calls = []

    def _complete(self, system, messages, max_tokens, cache_prefix_messages):
        if not self.outputs:
            raise LLMError("回放输出已用完", retryable=False)
        out = self.outputs.pop(0)
        if isinstance(out, Exception):
            raise out
        text = out(system, messages) if callable(out) else out
        self.calls.append({"system_chars": len(system), "messages": len(messages)})
        n_in = sum(len(m["content"]) for m in messages) // 2 + len(system) // 2
        return Completion(text=text, input_tokens=n_in, output_tokens=len(text) // 2, model=self.model)


def make_client(cfg: dict) -> BaseClient:
    p = (cfg.get("provider") or "anthropic").lower()
    if p in ("anthropic", "claude"):
        return AnthropicClient(cfg)
    if p in ("openai", "openai_compat", "openai-compatible"):
        return OpenAICompatClient(cfg)
    if p == "codex_sub":
        from fw.llm.codex import CodexSubClient
        return CodexSubClient(cfg)
    raise LLMError(f"未知 provider：{p}")


def cost_usd(c: Completion, pricing: dict) -> float | None:
    pi, po, pc = pricing.get("input"), pricing.get("output"), pricing.get("cache_read")
    if pi is None or po is None:
        return None
    uncached = max(0, c.input_tokens - (c.cache_read_tokens if pc is not None else 0))
    return round((uncached * pi + c.output_tokens * po + (c.cache_read_tokens * pc if pc is not None else 0)) / 1e6, 6)
