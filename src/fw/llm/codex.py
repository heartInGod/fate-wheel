"""GPT 兜底 provider（codex_sub）：openai-codex SDK 拉起本地 codex app-server，复用 ChatGPT 订阅登录态，不用 API Key。

- 登录态：codex_home/auth.json（默认 ~/.codex；WSL 里 `codex login --device-auth` 生成，权限 600，不进项目）。
- 代理只注入 codex 子进程（cfg proxy ← 环境变量 FW_CODEX_PROXY）；不要设全局 HTTPS_PROXY——urllib 会读它，把国内数据源也带上代理。
  WSL 是 NAT 网络时 Windows 上的代理要走主机 IP（重启后会变）：写 http://{wsl_host}:7897，启动 codex 时替换成当前默认网关。
- cwd 指向项目外的空目录：Codex 会读 cwd 到 git 根之间的 AGENTS.md，不能让它读到本项目的。
- 只读沙箱 + 拒绝一切提权 + developer 指令要求不用工具：它只当一个文本模型用，输出仍由 loop 解析 fw/turn JSON。
- 对话复用：system 与首条消息相同、历史前缀和上次返回吻合 → 沿用同一 thread，只发新增的 user 消息；
  否则（新对话 / 从主模型中途切过来）新开 thread，把历史拼成一段文本发过去。
- app-server 进程在 idle_s 秒无调用后自动关闭（常驻后台里不留长期子进程）；进程断开时下次调用重新拉起。
"""
from __future__ import annotations

import atexit
import hashlib
import os
import threading
import time

from fw.llm.client import BaseClient, Completion, LLMError

DEV_INSTRUCTIONS = ("你在一个无人值守的自动化分析流程里被调用：不要调用任何工具，不要读写文件、执行命令或联网搜索；"
                    "只根据对话里给出的内容，严格按 system 要求的格式直接作答。")
WORKDIR = os.path.expanduser("~/.cache/fate-wheel/codex-cwd")
CONV_TTL_S = 1800
CONV_MAX = 32


class _Host:
    """一个 codex app-server 进程：懒启动、并发闸、空闲自动关闭。"""

    def __init__(self, key, env: dict, cwd: str, max_concurrency: int, idle_s: float):
        self.key, self.env, self.cwd, self.idle_s = key, env, cwd, float(idle_s)
        self.sem = threading.BoundedSemaphore(max(1, int(max_concurrency)))
        self._lock = threading.Lock()
        self._codex = None
        self._active = 0
        self._last = time.time()
        self._timer = None
        self.gen = 0          # 每次（重新）拉起进程 +1；旧进程里的 thread 不能再用

    def codex(self):
        with self._lock:
            if self._codex is None:
                from openai_codex import Codex, CodexConfig
                os.makedirs(self.cwd, exist_ok=True)
                try:
                    self._codex = Codex(CodexConfig(env=self.env, cwd=self.cwd))
                except Exception as e:  # noqa: BLE001
                    raise LLMError(f"codex app-server 启动失败：{type(e).__name__}: {str(e)[:300]}", retryable=False,
                                   kind="codex_start") from None
                self.gen += 1
            return self._codex, self.gen

    def enter(self):
        with self._lock:
            self._active += 1
            if self._timer:
                self._timer.cancel()
                self._timer = None

    def leave(self):
        with self._lock:
            self._active -= 1
            self._last = time.time()
            if self._active == 0 and self._codex is not None:
                self._timer = threading.Timer(self.idle_s, self._idle_close)
                self._timer.daemon = True
                self._timer.start()

    def _idle_close(self):
        with self._lock:
            if self._active or time.time() - self._last < self.idle_s - 1:
                return
        self.close()

    def close(self):
        with self._lock:
            c, self._codex = self._codex, None
            if self._timer:
                self._timer.cancel()
                self._timer = None
        if c is not None:
            try:
                c.close()
            except Exception:  # noqa: BLE001
                pass


def wsl_host(route_file: str = "/proc/net/route") -> str | None:
    """默认路由网关（WSL NAT 下即 Windows 主机）；读不到返回 None。"""
    try:
        with open(route_file, encoding="ascii") as f:
            for line in f.readlines()[1:]:
                p = line.split()
                if len(p) > 2 and p[1] == "00000000":
                    return ".".join(str(b) for b in bytes.fromhex(p[2])[::-1])
    except (OSError, ValueError):
        pass
    return None


def resolve_proxy(proxy: str | None) -> str | None:
    if proxy and "{wsl_host}" in proxy:
        h = wsl_host()
        return proxy.replace("{wsl_host}", h) if h else None
    return proxy or None


_HOST: _Host | None = None
_HOST_LOCK = threading.Lock()


def host_for(cfg: dict) -> _Host:
    """按配置取（或换）进程级共享的 app-server；只保留一个。"""
    global _HOST
    home = os.path.expanduser(cfg.get("codex_home") or "~/.codex")
    env = {"CODEX_HOME": home}
    proxy = resolve_proxy(cfg.get("proxy"))
    if proxy:
        env.update(HTTPS_PROXY=proxy, HTTP_PROXY=proxy, NO_PROXY="localhost,127.0.0.1")
    key = (home, proxy, int(cfg.get("max_concurrency", 2)))
    with _HOST_LOCK:
        old = _HOST if _HOST is not None and _HOST.key != key else None
        if _HOST is None or old is not None:
            _HOST = _Host(key, env, WORKDIR, cfg.get("max_concurrency", 2), cfg.get("idle_s", 600))
        h = _HOST
    if old is not None:
        old.close()
    return h


@atexit.register
def _close_host():
    if _HOST is not None:
        _HOST.close()


def flatten(messages: list[dict]) -> str:
    if len(messages) == 1:
        return messages[0]["content"]
    parts = ["（以下是本次任务此前的对话记录，你是其中的 assistant。请接着回复最后一条 user 消息，格式要求不变。）"]
    for i, m in enumerate(messages):
        tag = "user（最新，请回复这一条）" if i == len(messages) - 1 else m["role"]
        parts.append(f"### {tag}\n{m['content']}")
    return "\n\n".join(parts)


_QUOTA = ("usagelimitexceeded", "usage limit", "usage_limit", "quota", "spend limit", "budgetexceeded")
_AUTH = ("unauthorized", "401", "not logged in", "log in again", "authentication", "refresh token", "token expired")
_RATE = ("ratelimitexceeded", "rate limit", "429", "serveroverloaded", "server overloaded")


def classify(e: Exception) -> LLMError:
    msg = f"{type(e).__name__}: {e}"[:500]
    low = msg.lower()
    try:
        from openai_codex.errors import TransportClosedError
    except ImportError:  # pragma: no cover
        TransportClosedError = ()  # noqa: N806
    if TransportClosedError and isinstance(e, TransportClosedError):
        return LLMError(f"codex 进程断开：{msg}", retryable=True, kind="transport")
    if any(k in low for k in _QUOTA):
        return LLMError(f"ChatGPT 订阅的 Codex 额度用完：{msg}", status=429, retryable=False, kind="quota")
    if any(k in low for k in _AUTH):
        return LLMError(f"Codex 登录失效（WSL 里重新 codex login --device-auth）：{msg}", status=401, retryable=False, kind="auth")
    if any(k in low for k in _RATE):
        return LLMError(f"Codex 限流 / 过载：{msg}", status=429, retryable=True, kind="rate")
    return LLMError(f"Codex 调用失败：{msg}", retryable=True, kind="network")


def _conv_key(system: str, messages: list[dict]) -> str:
    return hashlib.sha256((system + "\x00" + messages[0]["content"]).encode("utf-8")).hexdigest()


class CodexSubClient(BaseClient):
    provider = "codex_sub"

    def __init__(self, cfg: dict, host: _Host | None = None):
        super().__init__(cfg)
        self.req_model = cfg.get("model") or None          # None = codex CLI 默认模型
        self.model = self.req_model or "codex-default"     # 记录用（llm_calls / transcript）
        self._host = host
        self._convs: dict = {}
        self._lock = threading.Lock()


    def _expire(self, now):
        for k in [k for k, v in self._convs.items() if now - v["at"] > CONV_TTL_S]:
            del self._convs[k]
        while len(self._convs) > CONV_MAX:
            del self._convs[min(self._convs, key=lambda k: self._convs[k]["at"])]

    def _thread_for(self, host, codex, gen, key, system, messages):
        with self._lock:
            self._expire(time.time())
            st = self._convs.pop(key, None)     # pop = 占用；同 key 的并发调用会各自新开 thread
        if st and st["gen"] == gen and len(messages) > st["sent"]:
            prev, new = messages[st["sent"] - 1], messages[st["sent"]:]
            if prev["role"] == "assistant" and prev["content"] == st["reply"] and all(m["role"] == "user" for m in new):
                return st["thread"], "\n\n".join(m["content"] for m in new)
        from openai_codex import ApprovalMode, Sandbox
        thread = codex.thread_start(approval_mode=ApprovalMode.deny_all, base_instructions=system,
                                    developer_instructions=DEV_INSTRUCTIONS, ephemeral=True, model=self.req_model,
                                    sandbox=Sandbox.read_only, cwd=host.cwd)
        return thread, flatten(messages)

    def _run(self, thread, text, timeout):
        kw = {"effort": self.cfg["effort"]} if self.cfg.get("effort") else {}
        handle = thread.turn(text, **kw)
        box = {}

        def work():
            try:
                box["res"] = handle.run()
            except BaseException as e:  # noqa: BLE001
                box["err"] = e
        t = threading.Thread(target=work, daemon=True, name="codex-turn")
        t.start()
        t.join(timeout)
        if t.is_alive():
            try:
                handle.interrupt()
            except Exception:  # noqa: BLE001
                pass
            raise LLMError(f"Codex 调用超时（{timeout:.0f}s）", retryable=True, kind="timeout")
        if "err" in box:
            raise box["err"]
        return box["res"]

    def _complete(self, system, messages, max_tokens, cache_prefix_messages):
        host = self._host or host_for(self.cfg)
        timeout = float(self.cfg.get("timeout_s", 240))
        key = _conv_key(system, messages)
        host.enter()
        try:
            if not host.sem.acquire(timeout=timeout):
                raise LLMError(f"Codex 并发排队超过 {timeout:.0f}s", retryable=True, kind="timeout")
            try:
                codex, gen = host.codex()
                thread, text = self._thread_for(host, codex, gen, key, system, messages)
                res = self._run(thread, text, timeout)
            finally:
                host.sem.release()
        except LLMError:
            raise
        except Exception as e:  # noqa: BLE001
            err = classify(e)
            if err.kind == "transport":
                host.close()
            raise err from None
        finally:
            host.leave()
        reply = res.final_response or ""
        with self._lock:
            self._convs[key] = {"thread": thread, "gen": gen, "sent": len(messages) + 1, "reply": reply, "at": time.time()}
        u = res.usage.last if getattr(res, "usage", None) else None
        status = getattr(res, "status", None)
        return Completion(text=reply, input_tokens=getattr(u, "input_tokens", 0) or 0,
                          output_tokens=getattr(u, "output_tokens", 0) or 0,
                          cache_read_tokens=getattr(u, "cached_input_tokens", 0) or 0,
                          stop_reason=getattr(status, "value", status), model=self.model, raw={"id": getattr(res, "id", None)})
