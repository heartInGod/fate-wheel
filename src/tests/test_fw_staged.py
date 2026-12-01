"""v0.2 分层信号 / 逐股 verdict 与 v0.7 周度选股 / 执行计划 / 规则守卫（离线）。"""
import datetime as dt
import json
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fw_testbase import TempEnv  # noqa: E402

from fw import common as C  # noqa: E402
from fw import schema as SC  # noqa: E402
from fw.llm.client import ReplayClient  # noqa: E402


# ================================================================ 信号层

class CompressTest(TempEnv):
    def reg(self, **kw):
        e = {"id": "security.x", "compression": {"hash_fields": ["a"], "numeric_delta": {"v": 5}, "brief_strength": 0.5}}
        e.update(kw)
        return {"security.x": e}

    def card(self, a, v, st):
        from fw.signals import lenses as LZ
        return LZ.card("security.x", "600000", "浦发", "2026-11-27T09:00", st, "neutral", f"a={a}", {"a": a, "v": v})

    def test_three_levels_and_rerun(self):
        from fw.signals import compress as CP
        state = {}
        c1 = self.card(1, 10, 0.8)
        CP.compress([c1], self.reg(), state, trade_date="2026-11-27", run_tag="premarket")
        self.assertEqual(c1["compression"], "full")                 # 首次 + 强度达标
        c2 = self.card(1, 12, 0.8)
        CP.compress([c2], self.reg(), state, trade_date="2026-11-27", run_tag="0930")
        self.assertEqual(c2["compression"], "unchanged")            # hash 同、数值变化 2 < 5
        c3 = self.card(1, 20, 0.2)
        CP.compress([c3], self.reg(), state, trade_date="2026-11-27", run_tag="0945")
        self.assertEqual(c3["compression"], "brief")                # 数值变化 ≥5 但强度低
        c4 = self.card(1, 20, 0.2)                                   # 同一时点重跑：和更早那次比，不和自己比
        CP.compress([c4], self.reg(), state, trade_date="2026-11-27", run_tag="0945")
        self.assertEqual(c4["compression"], "brief")
        c5 = self.card(1, 20, 0.2)
        CP.compress([c5], self.reg(always_full=True), state, trade_date="2026-11-27", run_tag="1000")
        self.assertEqual(c5["compression"], "full")

    def test_change_direction_and_event(self):
        from fw.signals import compress as CP
        from fw.signals import lenses as LZ
        reg = {"security.x": {"id": "security.x", "compression": {"hash_fields": ["a"], "brief_strength": 0.3}},
               "security.e": {"id": "security.e", "event": True, "compression": {"hash_fields": ["a"], "brief_strength": 0.3}}}
        mk = lambda lens, a, d, st=0.8: LZ.card(lens, "600000", "浦发", "t", st, d, f"a={a}", {"a": a})  # noqa: E731
        state = {}
        c1 = mk("security.x", 1, "neutral")
        CP.compress([c1], reg, state, trade_date="d", run_tag="t1")
        self.assertIsNone(c1["change"])                                   # 首次出现不算变化
        c2 = mk("security.x", 2, "neutral")
        CP.compress([c2], reg, state, trade_date="d", run_tag="t2")
        self.assertIsNone(c2["change"])                                   # 内容变了但方向没变：数值刷新不算
        c3 = mk("security.x", 3, "negative")
        CP.compress([c3], reg, state, trade_date="d", run_tag="t3")
        self.assertEqual(c3["change"], "方向 neutral→negative")
        self.assertEqual(c3["prev_direction"], "neutral")
        c4 = mk("security.x", 4, "positive", st=0.1)
        CP.compress([c4], reg, state, trade_date="d", run_tag="t4")
        self.assertIsNone(c4["change"])                                   # 方向翻了但强度不够（brief）不算
        e1 = mk("security.e", "公告A", "positive")
        CP.compress([e1], reg, state, trade_date="d", run_tag="t1")
        self.assertEqual(e1["change"], "新事件")
        e2 = mk("security.e", "公告A", "positive")
        CP.compress([e2], reg, state, trade_date="d", run_tag="t2")
        self.assertIsNone(e2["change"])                                   # 同一事件不重复算

    def test_sign_delta(self):
        from fw.signals import compress as CP
        reg = {"security.x": {"id": "security.x", "compression": {"hash_fields": ["a"], "numeric_delta": {"v": "sign"}, "brief_strength": 0.1}}}
        state = {}
        CP.compress([self.card(1, 5, 0.5)], reg, state, trade_date="d", run_tag="t1")
        c = self.card(1, -3, 0.5)
        CP.compress([c], reg, state, trade_date="d", run_tag="t2")
        self.assertEqual(c["compression"], "full")
        self.assertIn("正负反转", c["reason"])


class LensTest(TempEnv):
    def test_registry_builders_and_cards_valid(self):
        from fw.signals import lenses as LZ
        from fw.signals import registry as RG
        for e in RG.load()["signals"]:
            if e["scope"] != "select":
                self.assertIn(e.get("builder") or e["id"], LZ.BUILDERS, e["id"])
            self.assertTrue(os.path.exists(RG.analyzer_path(e)), e["id"])
        ctx = LZ.Ctx(trade_date="2026-11-27", task="premarket", slot=None,
                     snap={"generated_at": "2026-11-27T08:00", "sector_flow_in": [{"name": "电子", "pct": 5.1, "main_net": 1e9}],
                           "policy_news": ["x 政策"], "indices": [{"symbol": "usNDX", "name": "纳指100", "pct": -1.2}]},
                     regime={"market_regime": {"regime": "strong", "label": "强势", "metrics": {"up_ratio": 80, "limit_up": 50}},
                             "pulse": {"level": "watch", "label": "护盘", "reasons": ["r"]}},
                     core={"600000": {"code": "600000", "zone": "buy", "zone_name": "买入区", "target": 12, "upside_pct": 30,
                                      "flags": [{"id": "below_ma20", "detail": "d"}], "system_lean": {"direction": "buy", "size": 100}}},
                     limits={"600000": {"max_buy_qty": 0, "max_buy_reason": "长线仓额度已满", "max_sell_qty": 100}})
        sec = {"code": "600000", "name": "浦发", "price": 10.0, "pct": 1.0, "tech": {"ma20": 9.5, "low20": 9.0, "high20": 11},
               "announcements_new": [{"title": "关于回购股份进展的公告"}], "fund_flow_5d": [{"date": "2026-11-27", "main_net": 1e7}]}
        from fw.sources import quotes
        cards = []
        with mock.patch.object(quotes, "KLINE_CACHE_DIR", os.path.join(self.tmp, "kline")):   # 不读真实 cache/kline
            for e in RG.load()["signals"]:
                if e["scope"] == "market":
                    cards += LZ.BUILDERS[e["id"]](ctx, e)
                elif e["scope"] == "security":
                    cards += LZ.BUILDERS[e["id"]](ctx, e, sec)
        for c in cards:
            self.assertEqual(SC.errors(c, "fw/signal_card"), [], c["lens"])
        by = {c["lens"]: c for c in cards}
        self.assertEqual(by["security.announcement"]["direction"], "positive")
        self.assertIn("core.600000.below_ma20", by["security.core_value"]["evidence_keys"])
        self.assertIn("数据不可用", by["security.trend_6m"]["summary"])          # 没有 K 线缓存 → 明说缺口
        self.assertEqual(by["security.risk"]["strength"], 1.0)


# ================================================================ 逐股 verdict + 聚合

def _ctx_doc(td):
    lim = {"002558": {"code": "002558", "name": "巨人网络", "held": True, "price": 18.0, "limit_up": 19.8, "limit_down": 16.2,
                      "lot": 100, "max_sell_qty": 1000, "max_buy_qty": 500, "max_buy_reason": "x", "advisory": {}, "sleeve": "core"},
           "600410": {"code": "600410", "name": "华胜天成", "held": False, "price": 11.0, "limit_up": 12.1, "limit_down": 9.9,
                      "lot": 100, "max_sell_qty": 0, "max_buy_qty": 2000, "max_buy_reason": "y", "advisory": {}, "sleeve": "trade"}}
    stocks = {c: {"md": f"### {v['name']} {c}\n- [sig.{c}.trend_6m] x\n", "name": v["name"], "role": "held" if v["held"] else "watch",
                  "held": v["held"], "sleeve": v["sleeve"], "evidence": [f"sig.{c}.trend_6m"]} for c, v in lim.items()}
    return {"task": "premarket", "trade_date": td, "slot": None, "run": {"degraded": [], "late": False, "as_of": None},
            "blocks": {"market_md": "# m\n- [sig.market.breadth] b\n", "account_md": "## a\n", "extras_md": "", "constraints_md": "## k\n",
                       "stocks": stocks, "order": list(lim)},
            "limits": lim, "evidence_index": ["sig.002558.trend_6m", "sig.600410.trend_6m", "sig.market.breadth", "plan.600410.e1"]}


def V_(code, action="hold", **kw):
    v = {"code": code, "action": action, "qty": 0, "reason": "r", "evidence": [f"sig.{code}.trend_6m"], "vs_system": "na",
         "confidence": "low", "analysis": "a"}
    v.update(kw)
    return v


class StagedDecideTest(TempEnv):
    def setUp(self):
        super().setUp()
        from fw.daily import DailyPack
        self.td = "2026-11-27"
        p = DailyPack(self.td)
        p.write_json("compute/context_premarket.json", "decision_context", _ctx_doc(self.td), name="context_premarket", critical=False)
        p.write_md("compute/context_premarket.md", "# ctx\n", name="context_premarket_md")

    def run_decide(self, outputs):
        from fw.agent import tasks
        client = ReplayClient(outputs)
        with mock.patch.object(tasks.OUT, "notify", return_value="shadow"), mock.patch.object(tasks.OUT, "alert", return_value="shadow"):
            return tasks.decide(self.td, "premarket", client=client), client

    def test_verdict_then_decision(self):
        v1 = {"type": "verdict", "verdicts": [V_("002558")]}
        v2 = {"type": "verdict", "verdicts": [V_("600410", "buy", qty=900, zone=[10.8, 11.0], sleeve="trade", tranche="e1",
                                                  evidence=["sig.600410.trend_6m", "plan.600410.e1"])]}
        dec = {"type": "decision", "decision": {"task": "premarket", "trade_date": self.td, "market_view": {"summary": "s"},
                                                "actions": [{k: v for k, v in V_("002558").items() if k != "analysis"},
                                                            {k: v for k, v in V_("600410", "buy", qty=900, zone=[10.8, 11.0], sleeve="trade",
                                                                                 tranche="e1").items() if k != "analysis"}],
                                                "notify": {"send": True}}}
        res, client = self.run_decide([json.dumps(v1), json.dumps(v2), json.dumps(dec)])
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["stages"]["verdicts"], 2)
        self.assertEqual(len(client.calls), 3)
        from fw.store import db
        with db.session() as conn:
            self.assertEqual(db.one(conn, "select count(*) n from stock_verdicts where trade_date=?", (self.td,))["n"], 2)
            stages = [r["stage"] for r in db.rows(conn, "select stage from llm_calls order by created_at")]
            adv = db.rows(conn, "select code, action, qty from advices")
        self.assertEqual(sorted(stages), ["decision", "verdict", "verdict"])
        self.assertIn({"code": "600410", "action": "buy", "qty": 900}, adv)

    def _cards(self, change):
        from fw.daily import DailyPack
        from fw.signals import lenses as LZ
        c = LZ.card("security.tech_levels", "002558", "巨人网络", "t", 0.8, "negative", "跌破 MA20", {})
        w = LZ.card("security.tech_levels", "600410", "华胜天成", "t", 0.8, "positive", "站上 MA20", {})
        for x in (c, w):
            x.update(compression="full", source_hash="h", reason="r", prev_direction="positive", change=None)
        c["change"] = change
        w["change"] = "方向 negative→positive"                              # 观察池的变化只写日志，不触发通知
        DailyPack(self.td).write_json("signals/cards_premarket.json", "signal_cards",
                                      {"run_tag": "premarket", "registry_version": 1, "market": [], "securities": {"002558": [c], "600410": [w]}},
                                      name="signals/cards_premarket", critical=False)

    def _hold_only(self):
        return [json.dumps({"type": "verdict", "verdicts": [V_("002558")]}), json.dumps({"type": "verdict", "verdicts": [V_("600410", "watch")]}),
                json.dumps({"type": "decision", "decision": {"task": "premarket", "trade_date": self.td, "market_view": {"summary": "s"},
                                                             "actions": [{k: v for k, v in V_("002558").items() if k != "analysis"},
                                                                         {k: v for k, v in V_("600410", "watch").items() if k != "analysis"}],
                                                             "notify": {"send": True}}})]

    def test_notify_only_on_actions_or_signal_change(self):
        from fw.agent import output as OUT
        self._cards(None)
        res, _ = self.run_decide(self._hold_only())
        self.assertEqual(res["notify"], "未发送（无操作建议与信号变化）")   # 模型说要发也不发：没有操作建议和持仓信号变化
        log = open(OUT.report_path(self.td), encoding="utf-8").read()
        self.assertIn("### 本次信号", log)
        self.assertIn("⚡[sig.600410.tech_levels]", log)                   # 日志里全部信号都写，观察池的变化也标出来

    def test_notify_on_held_signal_change(self):
        self._cards("方向 positive→negative")
        from fw.agent import tasks
        client = ReplayClient(self._hold_only())
        with mock.patch.object(tasks.OUT, "notify", return_value="shadow") as nt:
            res = tasks.decide(self.td, "premarket", client=client)
        self.assertEqual(res["notify"], "shadow")
        text = nt.call_args[0][1]
        self.assertIn("信号变化：", text)
        self.assertIn("巨人网络 支撑压力与均线位置：方向 positive→negative", text)
        self.assertIn("操作建议：无", text)
        self.assertNotIn("华胜天成", text)

    def test_verdict_revision_and_aggregate_fallback(self):
        bad = {"type": "verdict", "verdicts": [V_("002558"), V_("600410")]}           # 第一批多给了别人的结论 → 修订
        ok1 = {"type": "verdict", "verdicts": [V_("002558")]}
        ok2 = {"type": "verdict", "verdicts": [V_("600410", "watch")]}
        res, client = self.run_decide([json.dumps(bad), json.dumps(ok1), json.dumps(ok2), "不是 JSON", "x", "y"])
        self.assertEqual(res["status"], "partial")                                   # 聚合阶段失败 → 用草稿
        self.assertEqual(res["actions"], 2)

    # ---- 已读建议（控制台持仓总览）不重复推送
    def _buy_outputs(self):
        buy = dict(V_("600410", "buy", qty=900, zone=[10.8, 11.0], sleeve="trade", tranche="e1",
                      evidence=["sig.600410.trend_6m", "plan.600410.e1"]))
        return [json.dumps({"type": "verdict", "verdicts": [V_("002558")]}), json.dumps({"type": "verdict", "verdicts": [buy]}),
                json.dumps({"type": "decision", "decision": {"task": "premarket", "trade_date": self.td, "market_view": {"summary": "s"},
                                                             "actions": [{k: v for k, v in V_("002558").items() if k != "analysis"},
                                                                         {k: v for k, v in buy.items() if k != "analysis"}]}})]

    def _decide_mocked(self):
        from fw.agent import tasks
        with mock.patch.object(tasks.OUT, "notify", return_value="shadow") as nt:
            res = tasks.decide(self.td, "premarket", client=ReplayClient(self._buy_outputs()))
        return res, nt

    def _sent(self):
        from fw.store import db
        with db.session() as conn:
            return {r["code"]: r["sent"] for r in db.rows(conn, "select code, sent from advices")}

    def _mark(self, code, action, read=True):
        from fw.store import db, records
        with db.session() as conn:
            records.set_advice_read(conn, self.td, code, action, read)

    def test_unread_advice_notified(self):
        self._cards(None)
        res, nt = self._decide_mocked()
        self.assertEqual(res["notify"], "shadow")
        text = nt.call_args[0][1]
        self.assertIn("华胜天成 600410", text)
        self.assertNotIn("已读建议", text)
        self.assertEqual(self._sent()["600410"], 1)

    def test_read_advice_not_resent(self):
        from fw.agent import output as OUT
        self._cards(None)
        self._mark("600410", "buy")
        res, nt = self._decide_mocked()
        nt.assert_not_called()
        self.assertEqual(res["notify"], "未发送（建议均已读，无信号变化）")
        self.assertEqual(self._sent()["600410"], 0)
        log = open(OUT.report_path(self.td), encoding="utf-8").read()
        self.assertIn("🟢买入 华胜天成 600410", log)                          # 日志仍写全部建议
        self.assertIn("- 已读未重发：华胜天成600410 🟢买入", log)

    def test_read_advice_dropped_but_signal_change_sent(self):
        self._cards("方向 positive→negative")
        self._mark("600410", "buy")
        res, nt = self._decide_mocked()
        self.assertEqual(res["notify"], "shadow")
        text = nt.call_args[0][1]
        self.assertNotIn("华胜天成", text)
        self.assertIn("操作建议：无", text)
        self.assertIn("· 另有 1 条已读建议未重复发送", text)
        self.assertEqual(self._sent()["600410"], 0)

    def test_other_action_read_does_not_mute(self):
        self._cards(None)
        self._mark("600410", "sell")                                          # 动作不同算新建议
        res, nt = self._decide_mocked()
        self.assertEqual(res["notify"], "shadow")
        self.assertIn("华胜天成 600410", nt.call_args[0][1])

    def test_advice_rows_and_set_read(self):
        from fw import advices
        from fw.store import db, records
        self._cards(None)
        self._decide_mocked()
        with db.session() as conn:                                            # 盘中两个时点：一条买入、一条做T；外加被拒绝 / 复盘 / 持有 的不展示
            conn.execute("update decisions set created_at='2026-11-27T09:02:00+08:00' where task='premarket'")
            for slot, created, acts in (("10:00", "2026-11-27T10:02:00+08:00", [{"code": "600410", "name": "华胜天成", "action": "buy", "qty": 500,
                                                                                  "zone": [10.5, 10.6]}]),
                                        ("10:30", "2026-11-27T10:32:00+08:00", [{"code": "002558", "name": "巨人网络", "action": "t_pair", "qty": 200,
                                                                                  "zone": [18.5, 18.6], "back_zone": [18.0, 18.1]},
                                                                                 {"code": "002558", "name": "巨人网络", "action": "sell", "qty": 100,
                                                                                  "validation": "rejected"},
                                                                                 {"code": "002558", "name": "巨人网络", "action": "hold", "qty": 0}])):
                did = records.save_decision(conn, task="intraday", trade_date=self.td, slot=slot, run_id="r", llm_call_id=None,
                                            context_sha256="x", prompt_version="v1", payload={}, status="ok", advices=acts)
                conn.execute("update decisions set created_at=? where id=?", (created, did))
            records.save_decision(conn, task="review", trade_date=self.td, slot=None, run_id="r", llm_call_id=None, context_sha256="x",
                                  prompt_version="v1", payload={}, status="ok", advices=[{"code": "600410", "action": "sell", "qty": 100}])
        r = advices.rows(self.td)                                             # 同股同动作合并成最新一条，带当天次数
        self.assertEqual([(x["code"], x["action"], x["label"], x["times"]) for x in r["items"]],
                         [("002558", "t_pair", "盘中 10:30", 1), ("600410", "buy", "盘中 10:00", 2)])
        self.assertEqual(r["items"][1]["first_at"], "2026-11-27T09:02:00+08:00")
        self.assertEqual((r["unread"], r["read"]), (2, 0))
        r = advices.set_read("600410", "buy", trade_date=self.td)            # 已读 → 排到未读后面
        self.assertEqual([(x["code"], x["read"]) for x in r["items"]], [("002558", False), ("600410", True)])
        with db.session() as conn:                                            # 已读之后才出的同股同动作建议自动已读；决策重跑不丢已读
            records.save_decision(conn, task="intraday", trade_date=self.td, slot="11:00", run_id="r", llm_call_id=None,
                                  context_sha256="x", prompt_version="v1", payload={}, status="ok",
                                  advices=[{"code": "600410", "action": "buy", "qty": 300, "zone": [10.4, 10.5]}])
        r = advices.rows(self.td)
        self.assertEqual(r["unread"], 1)
        it = next(x for x in r["items"] if x["code"] == "600410")
        self.assertEqual((it["read"], it["label"], it["times"], it["qty"]), (True, "盘中 11:00", 3, 300))
        r = advices.set_read("600410", "buy", read=False, trade_date=self.td)
        self.assertEqual(r["read"], 0)
        r = advices.set_read("002558", None, trade_date=self.td)              # 省略动作 = 这只股全部
        self.assertEqual(r["read"], 1)
        with self.assertRaises(ValueError):
            advices.set_read("600410", "hold", trade_date=self.td)
        with self.assertRaises(ValueError):
            advices.set_read("600410", "t_pair", trade_date=self.td)          # 当天没有这只股的做T 建议
        with self.assertRaises(ValueError):
            advices.set_read("", "buy", trade_date=self.td)


class LoopBranchTest(TempEnv):
    def test_analyze_and_terminal_restriction(self):
        from fw.agent import validator as V
        from fw.llm.functions import FunctionRunner
        from fw.llm.loop import Limits, run_decision_loop
        calls = []

        def on_analyze(a):
            calls.append(a)
            return [{"lens": a[0]["lens"], "code": a[0]["code"], "ok": True, "evidence_key": "analysis.x", "analysis": {"conclusion": "c"}}]
        outs = [json.dumps({"type": "decision", "decision": {}}),               # 本阶段不接受 decision
                json.dumps({"type": "analyze", "why": "w", "analyses": [{"lens": "security.trend_6m", "code": "002558"}]}),
                json.dumps({"type": "verdict", "verdicts": [V_("002558")]})]
        res = run_decision_loop(client=ReplayClient(outs), system="s", context_md="c", runner=FunctionRunner("premarket", {}, {}),
                                validate=lambda t: V.check({"actions": t["verdicts"]}, {"002558": {"code": "002558"}}),
                                limits=Limits(), terminal=("verdict",), on_analyze=on_analyze)
        self.assertEqual(res.status, "ok")
        self.assertEqual(len(calls), 1)
        self.assertEqual(res.invalid_outputs, 1)


# ================================================================ 执行计划 / 两仓额度

class PlanTest(TempEnv):
    def test_state_machine(self):
        from fw import plans as PL
        p = PL.new_plan("600410", "华胜天成", "trade", horizon_months=3, start_date="2026-10-31", expected_return_pct=35,
                        target_position_yuan=21900, entry_tranches=3, first_zone=[10.5, 11.2])
        self.assertEqual(p["horizon_end_date"], "2027-01-31")
        self.assertEqual([t["at_return_pct"] for t in p["exit"]["tranches"]], [35, 56])
        self.assertEqual(PL.evaluate(p, None, 11.0, "2026-11-02")["status"], "planning")
        e = PL.evaluate(p, {"shares": 700, "cost": 10.9}, 11.2, "2026-11-03")
        self.assertEqual((e["status"], e["entry"]["tranches"][0]["status"], e["entry"]["tranches"][1]["status"]), ("building", "filled", "pending"))
        e = PL.evaluate(p, {"shares": 2000, "cost": 10.95}, 11.5, "2026-11-10")
        self.assertEqual(e["status"], "holding")
        e = PL.evaluate(p, {"shares": 2000, "cost": 10.95}, 15.0, "2026-11-25")
        self.assertEqual(e["status"], "exiting")                                  # 收益 37% ≥ 35%
        self.assertTrue(e["exit"]["tranches"][0]["reached"])
        e = PL.evaluate(p, {"shares": 2000, "cost": 10.95}, 11.5, "2027-01-25")
        self.assertEqual(e["status"], "exiting")                                  # 临近到期
        lines, keys = PL.render("600410", e)
        self.assertTrue({"plan.600410", "plan.600410.e1", "plan.600410.x1", "plan.600410.t"} <= keys)

    def test_refresh_bootstrap_and_flags(self):
        from fw import plans as PL
        pos = [{"code": "002558", "name": "巨人网络", "shares": 1700, "cost": 19.688, "price": 18.0}]
        lim = {"002558": {"sleeve": "core", "price": 18.0}}
        core = {"002558": {"target": 45}}
        r = PL.refresh("2026-11-27", pos, {"600410"}, lim, core)
        self.assertEqual(r["plans"], 1)
        doc = PL.load()
        p = doc["plans"]["002558"]
        self.assertEqual((p["sleeve"], p["horizon_months"], p["source"]), ("core", 12, "bootstrap"))
        self.assertEqual(p["exit"]["tranches"][1]["at_price"], 45)               # 长线兑现按估值目标价
        _, a = PL.create_from_selection(doc, {"code": "600410", "name": "华胜天成", "decision": "select", "sleeve": "trade",
                                               "horizon_months": 3, "expected_return_pct": 35, "entry_zone": [10.5, 11.2],
                                               "plan_seed": {"target_position_yuan": 99999, "entry_tranches": 3}}, "2026-11-28", 20000)
        self.assertEqual(doc["plans"]["600410"]["target_position_yuan"], 20000)   # 不超过单只上限
        PL.save(doc, [a])
        self.set_cfg(mode="live", shadow_dir=os.path.join(self.tmp, "shadow"))
        with mock.patch.object(PL, "ledger_path", return_value=os.path.join(self.tmp, "hh.json")):
            PL.save(doc)
            out = PL.apply_flags([{"code": "600410", "tranche": "e2", "plan_flags": ["plan_pause"], "validation": "pass", "reason": "r"}], "d1")
            self.assertEqual(out, ["600410 e2 → paused"])
            self.assertEqual(PL.load()["plans"]["600410"]["plan_version"], 2)

    def test_sleeve_rooms(self):
        from fw.compute import apply_sleeve_rooms
        snap = {"account": {"total_assets": 400000, "cash_available": 150000}}
        lim = {"A": {"code": "A", "held": True, "shares": 10000, "price": 19.0, "sleeve": "core", "max_buy_qty": 5000, "lot": 100},
               "B": {"code": "B", "held": False, "price": 10.0, "sleeve": "trade", "max_buy_qty": 0, "lot": 100}}
        params = {"sleeves": {"core": {"budget_frac": 0.5}, "trade": {"budget_frac": 0.5}},
                  "auto": {"sizing": {"cash_floor": 0, "position_cap": 0.2}}}
        out = apply_sleeve_rooms(lim, snap, {"B": {"sleeve": "core", "status": "planning"}}, params)
        self.assertEqual(out["core"]["room_yuan"], 10000)                         # 20 万预算 − 19 万市值
        self.assertEqual(lim["A"]["max_buy_qty"], 500)                            # 裁到长线仓余额
        self.assertEqual((lim["B"]["sleeve"], lim["B"]["max_buy_qty"]), ("core", 1000))   # 计划归属优先


# ================================================================ 守卫

class RuleGuardTest(TempEnv):
    def setUp(self):
        super().setUp()
        self.seed_holding()   # premarket 的前置条件「台账有持仓」

    def guard(self, flow, sched, now, trading=True, **kw):
        from fw.flows import common as G
        with mock.patch.object(G, "_scheduled_time", return_value=(sched, "rid")), \
             mock.patch.object(G.C, "now", return_value=now), \
             mock.patch.object(G, "is_trading_day", return_value=(trading, "test")):
            return G.deadline_guard(flow, **kw)

    def t(self, s):
        return dt.datetime.fromisoformat(s).replace(tzinfo=C.TZ)

    def test_stock_selection_saturday_prev_trading_day(self):
        g = self.guard("stock_selection", self.t("2026-11-28T10:00"), self.t("2026-11-28T10:01"))
        self.assertEqual((g.skip, g.trade_date), (False, "2026-11-27"))
        self.assertEqual(set(g.checks), {"calendar", "trade_date", "window", "dedup", "precondition"})
        g = self.guard("stock_selection", self.t("2026-11-27T10:00"), self.t("2026-11-27T10:01"))
        self.assertTrue(g.skip)
        self.assertIn("不是周六", g.reason)

    def test_weekly_only_last_trading_day(self):
        g = self.guard("weekly", self.t("2026-11-26T17:00"), self.t("2026-11-26T17:01"))
        self.assertTrue(g.skip)
        self.assertIn("最后一个交易日", g.reason)
        g = self.guard("weekly", self.t("2026-11-27T17:00"), self.t("2026-11-27T17:01"))
        self.assertFalse(g.skip)

    def test_watchdog_precondition(self):
        from fw.store import db, records
        g = self.guard("premarket_watchdog", self.t("2026-11-27T08:40"), self.t("2026-11-27T08:40"))
        self.assertFalse(g.skip)
        with db.session() as conn:
            records.run_start(conn, "p1", "premarket", "2026-11-27")
        g = self.guard("premarket_watchdog", self.t("2026-11-27T08:40"), self.t("2026-11-27T08:41"))
        self.assertTrue(g.skip)
        self.assertIn("precondition", g.reason)

    def test_force_keeps_unlisted_checks_and_bad_config(self):
        from fw.flows import common as G
        g = self.guard("premarket", self.t("2026-11-20T06:30"), self.t("2026-11-27T12:00"), trading=False, trade_date="2026-11-20", force=True)
        self.assertFalse(g.skip)
        self.assertEqual(g.checks["window"]["why"], "force 放行")
        bad = os.path.join(self.tmp, "g.json")
        with open(bad, "w") as f:
            json.dump({"_default": {"calendar": "weekday", "trade_date": "run_day", "window": {"deadline": "1"}, "dedup": "none",
                                    "precondition": [], "force": []}}, f)
        with self.assertRaises(G.GuardConfigError):
            G.load_rules(bad)

    def test_trading_day_before_open_ignores_quotes(self):
        from fw.flows import common as G
        from fw.sources import quotes
        closed = {"a_open_today": False}
        with mock.patch.object(G.C, "today_str", return_value="2026-11-30"), \
             mock.patch.object(quotes, "market_status", return_value=closed) as ms:
            with mock.patch.object(G.C, "now", return_value=self.t("2026-11-30T06:30")):
                self.assertTrue(G.is_trading_day("2026-11-30")[0])
                ms.assert_not_called()
            with mock.patch.object(G.C, "now", return_value=self.t("2026-11-30T10:00")):
                self.assertEqual(G.is_trading_day("2026-11-30"), (False, "market_status：今日 A 股休市"))


class ValidatorNoLimitTest(unittest.TestCase):
    def test_watch_without_limits_passes_buy_rejected(self):
        from fw.agent import validator as V
        acts = [{"code": "001280", "action": "watch", "qty": 0, "reason": "r", "evidence": []},
                {"code": "001281", "action": "buy", "qty": 100, "zone": [1, 1.1], "reason": "r", "evidence": []}]
        res = V.check({"actions": acts}, {})
        self.assertEqual([a["validation"] for a in res.actions], ["pass", "rejected"])


# ================================================================ 选股

def _kl(n, start=10.0, step=0.0, vol=1000):
    d0 = dt.date(2026, 6, 1)
    return [{"date": (d0 + dt.timedelta(days=i)).isoformat(), "open": start + step * i, "close": start + step * i,
             "high": start + step * i + 0.1, "low": start + step * i - 0.1, "volume": vol} for i in range(n)]


class SelectionTest(TempEnv):
    def test_screen_and_metrics_and_cards(self):
        from fw import selection as SEL
        from fw.sources import universe as U
        rows = [{"code": "600410", "name": "华胜天成", "market": "sh", "price": 10.9, "amount": 9e8, "total_mv": 1.2e10},
                {"code": "600001", "name": "*ST 某某", "market": "sh", "price": 3, "amount": 9e8, "total_mv": 5e9},
                {"code": "920001", "name": "北交", "market": "bj", "price": 3, "amount": 9e8, "total_mv": 5e9},
                {"code": "600002", "name": "小票", "market": "sh", "price": 3, "amount": 9e8, "total_mv": 1e9}]
        sc = U.screen_base(rows, {"min_total_mv_yi": 30, "min_amount_wan": 5000})
        self.assertEqual([r["code"] for r in sc["candidates"]], ["600410"])
        self.assertEqual(len(sc["rejected"]), 3)
        k = _kl(80, 20, -0.12) + [dict(r, volume=5000) for r in _kl(5, 10.5, 0.1)]
        m = SEL.kline_metrics(k)
        self.assertGreater(m["turnover_ratio_vs_ma20"], 3)
        self.assertLess(m["position_pct_from_high"], -20)
        cc = SEL.candidate_card("600410", {**rows[0], "industry": "IT服务", "pe_ttm": -5}, m, "2026-10-30",
                                {"median": {"IT服务": 3}, "rank": {"IT服务": 1}, "n": 10}, None)
        self.assertEqual(SC.errors({k_: v for k_, v in cc.items() if k_ != "metrics"}, "fw/selection_signal_card"), [])
        self.assertIn("估值锚失效", cc["risk_flags"][0])
        self.assertEqual(cc["lenses"]["select.fund_flow"]["summary"], SEL.NOT_DRILLED)
        self.assertIn("600410", SEL.one_line(cc))

    def test_selection_validator(self):
        from fw.agent.selection import _sel_validator
        val = _sel_validator(["600410", "603078"], {"sig.600410.weekly_return", "sleeve.trade"}, {"trade": 20000})
        r = val({"verdicts": [{"code": "600410", "decision": "select", "sleeve": "trade", "horizon_months": 6, "expected_return_pct": 35,
                               "entry_zone": [10, 11], "confidence": "high", "reason": "r", "evidence": ["sig.600410.weekly_return"],
                               "plan_seed": {"target_position_yuan": 30000}}]})
        self.assertFalse(r.accepted)
        text = "；".join(r.feedback)
        self.assertIn("603078", text)
        self.assertIn("≤ 3 个月", text)
        self.assertIn("单只上限", text)

    def test_write_watchlist(self):
        from fw.store import db, ledger
        from fw.store import watchlist as SW
        dp, hd = os.path.join(self.tmp, "wl", "fw.db"), os.path.join(self.tmp, "wl", "history")
        with db.session(dp) as conn:
            ledger.replace_watchlist(conn, [{"code": "000001", "name": "旧"}])
        hist = {"select_date": "2026-11-28", "trade_date": "2026-11-27", "universe": {}, "selected": [], "verdicts": []}
        out = SW.write_watchlist([{"code": "600410", "name": "华胜天成", "industry": "IT", "added": "2026-11-28",
                                   "source": "weekly-select-20261128", "focus": "短线仓 3个月"}], hist, dp, hd)
        with db.session(dp) as conn:
            self.assertEqual(ledger.watchlist_rows(conn), [{"code": "600410", "name": "华胜天成", "industry": "IT", "added": "2026-11-28",
                                                            "source": "weekly-select-20261128", "focus": "短线仓 3个月"}])
            self.assertEqual(db.one(conn, "SELECT active FROM watchlist WHERE code='000001'")["active"], 0)
        self.assertTrue(os.path.exists(os.path.join(hd, "2026-11-28.json")))
        with self.assertRaises(SC.SchemaError):
            SW.write_watchlist([], {"select_date": "x"}, dp, hd)
        self.assertEqual(out["rows"], 1)
        self.assertEqual(SW.paths()[0], os.path.join(self.tmp, "shadow", "fw.db"))   # 影子模式不碰线上库


if __name__ == "__main__":
    unittest.main()
