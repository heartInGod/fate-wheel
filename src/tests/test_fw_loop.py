"""决策循环、JSON 抽取、schema（含内置子集校验器）、函数注册表。"""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fw_testbase import TempEnv  # noqa: E402

from fw import schema as SC  # noqa: E402
from fw.agent import validator as V  # noqa: E402
from fw.llm.client import LLMError, ReplayClient  # noqa: E402
from fw.llm.functions import Fn, FunctionRunner  # noqa: E402
from fw.llm.loop import Limits, extract_json, run_decision_loop  # noqa: E402

LIM = {"002558": {"code": "002558", "price": 18.0, "limit_up": 19.8, "limit_down": 16.2, "lot": 100, "max_sell_qty": 1700,
                  "max_buy_qty": 600, "max_buy_reason": "x", "advisory": {}},
       "562500": {"code": "562500", "price": 1.1, "limit_up": 1.21, "limit_down": 0.99, "lot": 100, "max_sell_qty": 100,
                  "max_buy_qty": 0, "max_buy_reason": "交易仓超预算", "advisory": {}}}


def decision(actions):
    return {"type": "decision", "decision": {"task": "premarket", "trade_date": "2026-11-27",
                                             "market_view": {"summary": "s"}, "actions": actions}}


def A(**kw):
    a = {"code": "002558", "action": "buy", "qty": 100, "zone": [17.8, 18.0], "reason": "r", "evidence": [],
         "vs_system": "na", "confidence": "low"}
    a.update(kw)
    return a


def registry():
    return {"echo": Fn("echo", "回显", {"type": "object", "additionalProperties": False, "required": ["x"],
                                        "properties": {"x": {"type": "string"}}}, lambda ctx, x: "ok:" + x, 2, 100)}


class LoopTest(TempEnv):
    def run_loop(self, outputs, **lim):
        client = ReplayClient(outputs)
        runner = FunctionRunner("premarket", {"trade_date": "2026-11-27"}, registry())
        path = os.path.join(self.tmp, "t.json")
        res = run_decision_loop(client=client, system="sys", context_md="ctx", runner=runner,
                                validate=lambda d: V.check(d, LIM), limits=Limits(**lim), transcript_path=path)
        return res, json.load(open(path, encoding="utf-8"))

    def test_direct_decision(self):
        res, tr = self.run_loop([json.dumps(decision([A(qty=1000)]))])
        self.assertEqual((res.status, res.steps), ("ok", 1))
        self.assertEqual(res.validation.actions[0]["qty"], 600)
        self.assertEqual(tr["result"]["status"], "ok")

    def test_request_then_decision(self):
        req = {"type": "request", "why": "w", "requests": [{"id": "r1", "fn": "echo", "args": {"x": "a"}},
                                                            {"id": "r2", "fn": "nope", "args": {}},
                                                            {"id": "r3", "fn": "echo", "args": {"y": 1}}]}
        res, tr = self.run_loop([json.dumps(req), json.dumps(decision([A()]))])
        self.assertEqual(res.status, "ok")
        self.assertEqual(res.requests, 3)
        oks = [r["ok"] for r in tr["steps"][0]["results"]]
        self.assertEqual(oks, [True, False, False])

    def test_call_limit(self):
        req = {"type": "request", "why": "w", "requests": [{"id": f"r{i}", "fn": "echo", "args": {"x": "a"}} for i in range(1, 4)]}
        res, tr = self.run_loop([json.dumps(req), json.dumps(decision([A()]))])
        self.assertEqual([r["ok"] for r in tr["steps"][0]["results"]], [True, True, False])

    def test_invalid_streak_fails(self):
        res, _ = self.run_loop(["x", "y", "z", json.dumps(decision([A()]))])
        self.assertEqual(res.status, "no_decision")
        self.assertIn("invalid_output", res.error)

    def test_invalid_then_fixed(self):
        res, _ = self.run_loop(["说明文字", "```json\n" + json.dumps(decision([A()])) + "\n```"])
        self.assertEqual((res.status, res.invalid_outputs), ("ok", 1))

    def test_rejected_then_revised(self):
        bad = decision([A(code="562500", zone=[1.09, 1.1])])
        good = decision([A()])
        res, _ = self.run_loop([json.dumps(bad), json.dumps(good)])
        self.assertEqual((res.status, res.revisions), ("ok", 1))

    def test_revisions_exhausted_partial(self):
        bad = json.dumps(decision([A(code="562500", zone=[1.09, 1.1]), A()]))
        res, _ = self.run_loop([bad] * 4)
        self.assertEqual(res.status, "partial")
        self.assertEqual([a["validation"] for a in res.validation.actions], ["rejected", "pass"])

    def test_step_limit(self):
        req = json.dumps({"type": "request", "why": "w", "requests": [{"id": "r1", "fn": "echo", "args": {"x": "a"}}]})
        res, _ = self.run_loop([req] * 5, max_steps=3)
        self.assertEqual(res.status, "no_decision")
        self.assertIn("step_limit", res.error)

    def test_model_error_no_decision(self):
        res, _ = self.run_loop([LLMError("HTTP 401", status=401)])
        self.assertEqual(res.status, "no_decision")

    def test_token_budget(self):
        res, _ = self.run_loop([json.dumps(decision([A()]))], per_call_input_tokens=1)
        self.assertIn("budget", res.error)


class ParseSchemaTest(TempEnv):
    def test_extract_json(self):
        self.assertEqual(extract_json('前言 {"a": "}{", "b": {"c": 1}} 后记'), {"a": "}{", "b": {"c": 1}})
        with self.assertRaises(ValueError):
            extract_json('{"a": 1')

    def test_turn_schema_and_mini_parity(self):
        good = decision([A()])
        bad = {"type": "decision", "decision": {"task": "premarket", "trade_date": "2026-11-27", "market_view": {"summary": "s"},
                                                "actions": [A(action="yolo")]}}
        extra = {"type": "request", "why": "w", "requests": [{"id": "x1", "fn": "echo", "args": {}}]}
        for inst, ok in ((good, True), (bad, False), (extra, False)):
            self.assertEqual(not SC.errors(inst, "fw/turn"), ok)
            self.assertEqual(not SC._Mini(SC.load("fw/turn")).check(inst), ok)

    def test_core_state_forbids_action(self):
        item = {"code": "1", "zone": "buy", "flags": [], "limits": {"max_buy_qty": 0, "max_sell_qty": 0}, "advisory": {}}
        self.assertFalse(SC.errors({"items": [item], "summary": {}}, "fw/core_state"))
        self.assertTrue(SC.errors({"items": [dict(item, action="买入")], "summary": {}}, "fw/core_state"))


class HeadersTest(unittest.TestCase):
    def test_parse_headers(self):
        from fw.llm.config import parse_headers
        self.assertEqual(parse_headers("X-Sub-Module: claude-code-internal"), {"X-Sub-Module": "claude-code-internal"})
        self.assertEqual(parse_headers("A: 1; B: x:y"), {"A": "1", "B": "x:y"})
        self.assertEqual(parse_headers('{"A": "1"}'), {"A": "1"})
        self.assertEqual(parse_headers(""), {})

    def test_client_sends_extra_headers(self):
        from fw.llm import client as CL
        seen = {}

        def fake_post(url, headers, body, timeout):
            seen.update(url=url, headers=headers)
            return {"content": [{"type": "text", "text": "{}"}], "usage": {"input_tokens": 1, "output_tokens": 1}}

        orig = CL._post
        CL._post = fake_post
        try:
            c = CL.AnthropicClient({"base_url": "https://x/v1", "model": "m", "api_key": "k", "max_retries": 0,
                                    "headers": {"X-Sub-Module": "claude-code-internal"}})
            c.complete("s", [{"role": "user", "content": "u"}])
        finally:
            CL._post = orig
        self.assertEqual(seen["url"], "https://x/v1/messages")
        self.assertEqual(seen["headers"]["X-Sub-Module"], "claude-code-internal")
        self.assertEqual(seen["headers"]["x-api-key"], "k")


if __name__ == "__main__":
    unittest.main()
