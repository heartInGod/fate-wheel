"""调用级模型兜底（fw/llm/failover.py）与 GPT 兜底 provider codex_sub（fw/llm/codex.py）。离线：Codex 用假 SDK 对象。"""
import json
import os
import sys
import threading
import time
import unittest
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fw_testbase import TempEnv  # noqa: E402

from fw.llm import failover as FO  # noqa: E402
from fw.llm.client import LLMError, OpenAICompatClient, ReplayClient  # noqa: E402

try:
    import openai_codex  # noqa: F401
    HAS_CODEX = True
except ImportError:
    HAS_CODEX = False

NET = LLMError("网络错误：timed out", retryable=True)
MSG = [{"role": "user", "content": "ctx"}]


class FailoverTest(unittest.TestCase):
    def setUp(self):
        self.events = []
        self.br = FO.Breaker(fails=2, window_s=60, cooldown_s=300)

    def fc(self, primary, backup):
        p, b = ReplayClient(primary, model="claude"), ReplayClient(backup, model="gpt")
        return FO.FailoverClient([("default", p), ("fallback", b)], breaker=self.br,
                                 on_event=lambda *a: self.events.append(a[:2])), p, b

    def test_network_error_switches_and_sticks(self):
        c, p, b = self.fc([NET], ["a1", "a2"])
        self.assertEqual(c.complete("s", MSG).text, "a1")
        self.assertEqual((c.model, c.switched_from), ("gpt", "default"))
        self.assertEqual(c.complete("s", MSG).text, "a2")          # 粘性：不再回主模型
        self.assertEqual(len(p.calls), 0)
        self.assertIn(("switch", "default"), self.events)

    def test_non_network_error_not_switched(self):
        c, p, b = self.fc([LLMError("HTTP 400: bad", status=400)], ["x"])
        with self.assertRaises(LLMError):
            c.complete("s", MSG)
        self.assertEqual(b.outputs, ["x"])

    def test_last_member_error_raised(self):
        c, _, _ = self.fc([NET], [LLMError("Codex 调用失败", retryable=True)])
        with self.assertRaises(LLMError):
            c.complete("s", MSG)

    def test_primary_ok_no_switch(self):
        c, _, b = self.fc(["p"], ["x"])
        self.assertEqual((c.complete("s", MSG).text, c.provider, c.model), ("p", "replay", "claude"))
        self.assertEqual(b.outputs, ["x"])

    def test_breaker_open_skip_probe_recover(self):
        for _ in range(2):
            self.fc([NET], ["b"])[0].complete("s", MSG)
        self.assertIn(("open", "default"), self.events)
        c, p, _ = self.fc(["unused"], ["b"])                     # 熔断中：新实例直接用后备
        self.assertEqual(c.complete("s", MSG).text, "b")
        self.assertEqual(p.outputs, ["unused"])
        self.br._st["default"]["open_until"] = time.time() - 1   # 冷却结束：放一次探测
        c, _, _ = self.fc(["back"], ["b"])
        self.assertEqual(c.complete("s", MSG).text, "back")
        self.assertIn(("recover", "default"), self.events)
        self.assertFalse(self.br.is_open("default"))

    def test_probe_failure_reopens_without_new_alert(self):
        for _ in range(2):
            self.fc([NET], ["b"])[0].complete("s", MSG)
        self.br._st["default"]["open_until"] = time.time() - 1
        self.fc([NET], ["b"])[0].complete("s", MSG)
        self.assertTrue(self.br.is_open("default"))
        self.assertEqual([e for e in self.events if e[0] == "open"], [("open", "default")])


class BuildTest(TempEnv):
    def write_cfg(self, cfg):
        p = os.path.join(self.tmp, "llm.json")
        with open(p, "w", encoding="utf-8") as f:
            json.dump(cfg, f)
        os.environ["FW_LLM_CONFIG"] = p

    def tearDown(self):
        os.environ.pop("FW_LLM_CONFIG", None)
        super().tearDown()

    def test_chain(self):
        m = {"provider": "openai_compat", "base_url": "http://x/v1", "model": "m", "api_key": "k", "max_retries": 3}
        self.write_cfg({"default": m, "fallback": {**m, "model": "g"},
                        "failover": {"chain": ["default", "fallback"], "primary_max_retries": 1}})
        c = FO.build("default")
        self.assertIsInstance(c, FO.FailoverClient)
        self.assertEqual([(r, x.cfg["max_retries"]) for r, x in c.members], [("default", 1), ("fallback", 3)])
        self.assertIsInstance(FO.build("fallback"), OpenAICompatClient)     # 不是链首：普通客户端

    def test_unready_fallback_skipped(self):
        m = {"provider": "openai_compat", "base_url": "http://x/v1", "model": "m", "api_key": "k"}
        self.write_cfg({"default": m, "fallback": {"provider": "codex_sub", "codex_home": os.path.join(self.tmp, "nocodex")},
                        "failover": {"chain": ["default", "fallback"]}})
        self.assertIsInstance(FO.build("default"), OpenAICompatClient)


# ---------------------------------------------------------------- codex_sub（假 SDK）

class FakeHandle:
    def __init__(self, thread, text):
        self.thread, self.text = thread, text

    def run(self):
        self.thread.inputs.append(self.text)
        if self.thread.codex.fail:
            raise self.thread.codex.fail
        if self.thread.codex.delay:
            time.sleep(self.thread.codex.delay)
        return SimpleNamespace(final_response=f"r{len(self.thread.inputs)}", id="t",
                               usage=SimpleNamespace(last=SimpleNamespace(input_tokens=10, output_tokens=2, cached_input_tokens=3)),
                               status=SimpleNamespace(value="completed"))

    def interrupt(self):
        self.thread.codex.interrupted = True


class FakeThread:
    def __init__(self, codex, kw):
        self.codex, self.kw, self.inputs = codex, kw, []

    def turn(self, text, **kw):
        return FakeHandle(self, text)


class FakeCodex:
    def __init__(self):
        self.threads, self.fail, self.delay, self.interrupted = [], None, 0, False

    def thread_start(self, **kw):
        t = FakeThread(self, kw)
        self.threads.append(t)
        return t


class FakeHost:
    def __init__(self):
        self.codex_obj, self.gen, self.cwd, self.closed = FakeCodex(), 1, "/tmp/empty", 0
        self.sem = threading.BoundedSemaphore(2)

    def codex(self):
        return self.codex_obj, self.gen

    def enter(self):
        pass

    def leave(self):
        pass

    def close(self):
        self.closed += 1


@unittest.skipUnless(HAS_CODEX, "未安装 openai-codex")
class CodexSubTest(unittest.TestCase):
    def client(self, **cfg):
        from fw.llm.codex import CodexSubClient
        self.host = FakeHost()
        return CodexSubClient({"provider": "codex_sub", "max_retries": 0, **cfg}, host=self.host)

    def test_thread_reuse_sends_only_new_message(self):
        c = self.client()
        r1 = c.complete("SYS", MSG)
        self.assertEqual((r1.text, r1.input_tokens, r1.output_tokens, r1.cache_read_tokens, r1.model), ("r1", 10, 2, 3, "codex-default"))
        th = self.host.codex_obj.threads[0]
        self.assertEqual(th.kw["base_instructions"], "SYS")
        self.assertEqual((th.kw["sandbox"].value, th.kw["approval_mode"].value, th.kw["model"]), ("read-only", "deny_all", None))
        msgs = MSG + [{"role": "assistant", "content": r1.text}, {"role": "user", "content": "obs1"}]
        self.assertEqual(c.complete("SYS", msgs).text, "r2")
        self.assertEqual(len(self.host.codex_obj.threads), 1)
        self.assertEqual(th.inputs, ["ctx", "obs1"])

    def test_mid_conversation_switch_flattens_history(self):
        c = self.client(model="gpt-x")
        msgs = MSG + [{"role": "assistant", "content": "主模型的回复"}, {"role": "user", "content": "obs1"}]
        c.complete("SYS", msgs)
        th = self.host.codex_obj.threads[0]
        self.assertEqual(th.kw["model"], "gpt-x")
        self.assertIn("主模型的回复", th.inputs[0])
        self.assertIn("user（最新，请回复这一条）\nobs1", th.inputs[0])

    def test_different_system_new_thread(self):
        c = self.client()
        c.complete("A", MSG)
        c.complete("B", MSG)
        self.assertEqual(len(self.host.codex_obj.threads), 2)

    def test_error_classification(self):
        from fw.llm.codex import classify
        self.assertEqual((classify(RuntimeError("usageLimitExceeded: ...")).kind, classify(RuntimeError("usageLimitExceeded")).retryable),
                         ("quota", False))
        self.assertEqual(classify(RuntimeError("unauthorized")).kind, "auth")
        e = classify(RuntimeError("stream disconnected before completion"))
        self.assertEqual((e.kind, e.retryable), ("network", True))
        c = self.client()
        self.host.codex_obj.fail = RuntimeError("error sending request: connection refused")
        with self.assertRaises(LLMError) as cm:
            c.complete("S", MSG)
        self.assertTrue(cm.exception.retryable)

    def test_timeout_interrupts(self):
        c = self.client(timeout_s=0.2)
        self.host.codex_obj.delay = 1
        with self.assertRaises(LLMError) as cm:
            c.complete("S", MSG)
        self.assertEqual(cm.exception.kind, "timeout")
        self.assertTrue(self.host.codex_obj.interrupted)

    def test_wsl_host_proxy(self):
        from fw.llm import codex as CX
        p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_route_tmp")
        with open(p, "w", encoding="ascii") as f:
            f.write("Iface\tDestination\tGateway\tFlags\n eth0\t0010A8C0\t00000000\t0001\n eth0\t00000000\t01101BAC\t0003\n")
        try:
            self.assertEqual(CX.wsl_host(p), "172.27.16.1")
        finally:
            os.remove(p)
        self.assertEqual(CX.resolve_proxy("http://1.2.3.4:7897"), "http://1.2.3.4:7897")
        self.assertIsNone(CX.resolve_proxy(None))

    def test_failover_into_codex(self):
        c = FO.FailoverClient([("default", ReplayClient([NET], model="claude")), ("fallback", self.client())],
                              breaker=FO.Breaker(), on_event=lambda *a: None)
        self.assertEqual((c.complete("S", MSG).text, c.provider), ("r1", "codex_sub"))


if __name__ == "__main__":
    unittest.main()
