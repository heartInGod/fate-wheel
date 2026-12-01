"""调用级兜底：按 config/llm.json 的 failover.chain 依次尝试模型；网络类错误当场换下一个，不必等整个 decide 步骤失败重跑。

- 只有 LLMError.retryable（网络错误 / 超时 / 408 / 409 / 429 / 5xx，且本模型内重试已用尽）才切换；
  400 / 401 / 403 / 额度用完等直接抛：换模型解决不了，或需要人处理（decide 会照常发「无决策」告警）。
- 粘性：一个 FailoverClient 实例（≈ 一轮决策循环 / 一个分析器）切到后备后不再切回，避免同一决策在两个模型间来回。
- 熔断（进程内、按 ref）：window_s 内失败 fails 次 → 打开 cooldown_s，期间新实例直接从后备开始；冷却后放一次探测，
  成功即恢复。打开时追加业务日志并发一次系统告警，恢复时追加业务日志。链上最后一个模型从不跳过。
"""
from __future__ import annotations

import threading
import time

from fw import common as C
from fw.llm import config as LC
from fw.llm.client import BaseClient, LLMError, make_client


class Breaker:
    def __init__(self, fails=3, window_s=180, cooldown_s=300):
        self.fails, self.window_s, self.cooldown_s = int(fails), float(window_s), float(cooldown_s)
        self._lock = threading.Lock()
        self._st: dict = {}       # ref -> {"fails": [ts], "open_until": float|None, "probing": bool}

    def configure(self, fails=3, window_s=180, cooldown_s=300):
        with self._lock:
            self.fails, self.window_s, self.cooldown_s = int(fails), float(window_s), float(cooldown_s)

    def _s(self, ref):
        return self._st.setdefault(ref, {"fails": [], "open_until": None, "probing": False})

    def skip(self, ref, now=None) -> bool:
        now = now or time.time()
        with self._lock:
            s = self._s(ref)
            if s["open_until"] is None:
                return False
            if now < s["open_until"] or s["probing"]:
                return True
            s["probing"] = True       # 冷却已过：放这一次探测
            return False

    def is_open(self, ref) -> bool:
        with self._lock:
            return self._s(ref)["open_until"] is not None

    def success(self, ref):
        with self._lock:
            s = self._s(ref)
            was_open = s["open_until"] is not None
            self._st[ref] = {"fails": [], "open_until": None, "probing": False}
        return "recover" if was_open else None

    def failure(self, ref, now=None):
        now = now or time.time()
        with self._lock:
            s = self._s(ref)
            if s["probing"]:
                s.update(probing=False, open_until=now + self.cooldown_s)
                return None
            s["fails"] = [t for t in s["fails"] if now - t <= self.window_s] + [now]
            if s["open_until"] is None and len(s["fails"]) >= self.fails:
                s["open_until"] = now + self.cooldown_s
                return "open"
        return None

    def reset(self):
        with self._lock:
            self._st.clear()


BREAKER = Breaker()


def report_event(kind, ref, nxt, err, cooldown_s):
    """熔断打开 / 恢复 / 单次切换的记录；任何异常都吞掉，不能影响模型调用本身。"""
    try:
        from fw.util import logroll
        logroll.logger("fw.llm").warning("LLM failover %s: %s -> %s: %s", kind, ref, nxt, str(err or "")[:300],
                                         extra={"file_only": True})
    except Exception:  # noqa: BLE001
        pass
    if kind not in ("open", "recover"):
        return
    try:
        from fw.agent import output as OUT
        d = C.today_str()
        if kind == "open":
            OUT.append_log(d, f"\n> {C.iso()} LLM：主模型 {ref} 网络异常，熔断 {int(cooldown_s)}s，调用切到后备 {nxt}"
                              f"（{str(err)[:200]}）\n")
            OUT.alert(f"主模型 {ref} 网络异常，已切到后备 {nxt}", f"{str(err)[:300]}；{int(cooldown_s)}s 后自动探测主模型", d,
                      dedup_key=f"llm-breaker-{ref}-{C.now().strftime('%Y%m%d%H%M')}")
        else:
            OUT.append_log(d, f"\n> {C.iso()} LLM：主模型 {ref} 已恢复，调用切回 {ref}\n")
    except Exception:  # noqa: BLE001
        pass


class FailoverClient(BaseClient):
    def __init__(self, members: list[tuple[str, BaseClient]], breaker: Breaker = BREAKER, on_event=report_event):
        super().__init__({"max_retries": 0})
        self.members, self.breaker, self.on_event = members, breaker, on_event
        self._lock = threading.Lock()
        self._idx = 0
        self.active = members[0][1]
        self.switched_from: str | None = None

    @property
    def provider(self):
        return self.active.provider

    @property
    def model(self):
        return self.active.model

    @model.setter
    def model(self, _v):      # BaseClient.__init__ 会赋值；以当前生效的成员为准
        pass

    def _emit(self, kind, i, err):
        if kind:
            nxt = self.members[i + 1][0] if i + 1 < len(self.members) else None
            self.on_event(kind, self.members[i][0], nxt, err, self.breaker.cooldown_s)

    def complete(self, system, messages, max_tokens=None, cache_prefix_messages: int = 1):
        with self._lock:
            start = self._idx
        last = None
        n = len(self.members)
        for i in range(start, n):
            ref, cl = self.members[i]
            final = i == n - 1
            if not final and self.breaker.skip(ref):
                continue
            try:
                c = cl.complete(system, messages, max_tokens, cache_prefix_messages)
            except LLMError as e:
                if final or not e.retryable:
                    raise
                self._emit(self.breaker.failure(ref), i, e)
                self._emit("switch", i, e)
                last = e
                continue
            if not final:
                self._emit(self.breaker.success(ref), i, None)
            with self._lock:
                if i > self._idx:
                    self.switched_from = self.switched_from or self.members[self._idx][0]
                    self._idx = i
                self.active = cl
            return c
        raise last or LLMError("没有可用的模型", retryable=False)  # pragma: no cover（最后一个从不跳过）


def build(ref: str = "default") -> BaseClient:
    """ref 是 failover.chain 的第一个 → 带兜底的 FailoverClient；否则 / 后备都没就绪 → 普通客户端。"""
    fo = LC.failover_cfg()
    chain = [str(r) for r in fo.get("chain") or []]
    if not chain or chain[0] != ref:
        return make_client(LC.model_cfg(ref))
    BREAKER.configure(**(fo.get("breaker") or {}))
    members = []
    for r in chain:
        if r != ref and not LC.ready(r)[0]:
            continue
        m = LC.model_cfg(r)
        members.append((r, m))
    if len(members) == 1:
        return make_client(members[0][1])
    out = []
    for j, (r, m) in enumerate(members):
        if j < len(members) - 1 and fo.get("primary_max_retries") is not None:
            m = {**m, "max_retries": int(fo["primary_max_retries"])}
        out.append((r, make_client(m)))
    return FailoverClient(out)
