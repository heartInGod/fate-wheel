"""SQLite 台账、每日数据包、截止时间守卫、检索作业（离线）。"""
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


class StoreTest(TempEnv):
    def setUp(self):
        super().setUp()
        p = mock.patch("fw.sources.ops.trading_days", return_value=[dt.date(2026, 11, 26), dt.date(2026, 11, 27)])
        p.start()
        self.addCleanup(p.stop)

    def test_holdings_operations_account_roundtrip(self):
        from fw.store import db, ledger
        with db.session() as conn:
            with self.assertRaises(ValueError):
                ledger.set_holding(conn, "600353", cost=19.8)                       # 新建必须给持仓数量
            with self.assertRaises(ValueError):
                ledger.set_holding(conn, "600353", shares=100, available_base=200)
            h = ledger.set_holding(conn, "sh600353", name="旭光电子", market_type="A股", shares=3000, available_base=1500,
                                   cost=19.8, base_date="2026-11-26", stance="只做T", by="test")
            self.assertEqual(h["code"], "600353")
            ledger.set_holding(conn, "0100.HK", name="MINIMAX", market_type="港股通", shares=60, cost=160, currency="HKD")
            ledger.set_holding(conn, "600353", cost=19.5)                           # 只改给出的字段
            rows = ledger.holdings_rows(conn, derive=False)
            self.assertEqual([r["code"] for r in rows], ["600353", "00100"])
            self.assertEqual((rows[0]["shares"], rows[0]["available"], rows[0]["cost"], rows[0]["stance"]), (3000, 1500, 19.5, "只做T"))
            self.assertEqual(rows[0]["base_date"], dt.date(2026, 11, 26))
            self.assertEqual(rows[1]["available"], 60)                              # 可用默认等于持仓

            # T+1 推导：基准日冻结的 1500 次日解冻
            self.assertEqual(ledger.holdings_rows(conn, today=dt.date(2026, 11, 27))[0]["available"], 3000)
            with self.assertRaises(ValueError):
                ledger.add_operation(conn, trade_date="2026-11-27", side="sell", code="600353", qty=10 ** 9, price=1.0)
            with self.assertRaises(ValueError):
                ledger.add_operation(conn, trade_date="2026-11-27", side="buy", code="600353", qty=-1, price=1.0)
            with self.assertRaises(ValueError):
                ledger.add_operation(conn, trade_date="2026-11-27", side="sell", code="000001", qty=100, price=1.0)
            ledger.add_operation(conn, trade_date="2026-11-27", side="sell", code="000001", qty=100, price=1.0,
                                 check_available=False)                             # 补录真实成交
            rid = ledger.add_operation(conn, trade_date="2026-11-27", trade_time="10:05", side="buy", code="600353",
                                       qty=500, price=19.0, note="test")
            self.assertTrue(rid)
            self.assertEqual(len(ledger.operations_rows(conn, "2026-11-27")), 2)
            self.assertEqual(ledger.operations_rows(conn, "2026-11-26"), [])
            self.assertEqual(ledger.holdings_rows(conn, today=dt.date(2026, 11, 27))[0]["locked_today"], 500)

            self.assertEqual(ledger.account_row(conn), {})
            ledger.add_account_snapshot(conn, as_of_date="2026-11-26", total_assets=100000, cash=1000)
            ledger.add_account_snapshot(conn, as_of_date="2026-11-27", total_assets=120000, cash=2000)
            self.assertEqual((ledger.account_row(conn)["total_assets"], ledger.account_row(conn)["cash_available"]), (120000, 2000))

            self.assertEqual(ledger.set_stance(conn, "600353", "长线持有", by="test"), "只做T")
            with self.assertRaises(KeyError):
                ledger.set_stance(conn, "000002", "x")
            self.assertTrue(ledger.remove_holding(conn, "0100.HK"))
            self.assertFalse(ledger.remove_holding(conn, "0100.HK"))
            reasons = [r["reason"] for r in db.rows(conn, "SELECT reason FROM holdings_history WHERE code='600353' ORDER BY id")]
            self.assertEqual(reasons, ["create", "update", "stance"])
            self.assertTrue(ledger.reconcile(conn)["checked"] == 1)

            out = ledger.export_csv(os.path.join(self.tmp, "exp"), conn)
        self.assertEqual(sorted(os.path.basename(p) for p in out), ["account.csv", "holdings.csv", "operations.csv", "watchlist.csv"])
        with open(os.path.join(self.tmp, "exp", "holdings.csv"), encoding="utf-8-sig") as f:
            self.assertEqual(f.read().splitlines()[1], "旭光电子,sh600353,A股,3000,1500,19.5,CNY,长线持有,2026-11-26")
        with db.session() as conn:
            n_files = len([f for f in os.listdir(db.MIGRATIONS_DIR) if f.endswith(".sql")])
            self.assertEqual(conn.execute("select count(*) from schema_migrations").fetchone()[0], n_files)

    def test_replace_watchlist_keeps_removed_inactive(self):
        from fw.sources import watchlist as wl
        from fw.store import db, ledger
        with db.session() as conn:
            ledger.replace_watchlist(conn, [{"code": "600410", "name": "华胜天成", "focus": "a  b"},
                                            {"code": "sz000001", "name": "平安银行"}])
            ledger.replace_watchlist(conn, [{"code": "000001", "name": "平安银行", "added": "2026-11-28"}])
            self.assertEqual(db.one(conn, "SELECT active FROM watchlist WHERE code='600410'")["active"], 0)
        self.assertEqual([(w["code"], w["added"]) for w in wl.watchlist()], [("000001", "2026-11-28")])

    def test_manual_watch_add_rm(self):
        from fw.store import db, ledger
        with db.session() as conn:
            ledger.replace_watchlist(conn, [{"code": "000001", "name": "平安银行", "source": "weekly-select-20261128"}])
            w = ledger.add_watch(conn, "sh603078", name="江化微")
            self.assertEqual((w["code"], w["name"], w["source"]), ("603078", "江化微", "manual"))
            ledger.add_watch(conn, "603078", focus="半导体材料")          # 再加一次：只更新给出的字段，名字保留
            rows = ledger.watchlist_rows(conn)
            self.assertEqual([(r["code"], r["name"], r["focus"]) for r in rows],
                             [("000001", "平安银行", ""), ("603078", "江化微", "半导体材料")])
            self.assertTrue(ledger.remove_watch(conn, "603078"))
            self.assertFalse(ledger.remove_watch(conn, "603078"))
            self.assertEqual([r["code"] for r in ledger.watchlist_rows(conn)], ["000001"])

    def test_import_files_idempotent(self):
        from fw.store import ledger
        r1 = ledger.import_files(by="test")
        r2 = ledger.import_files(by="test")
        self.assertEqual(r2["signal_events_added"], 0)
        self.assertEqual(r1["premises"], r2["premises"])


class DailyTest(TempEnv):
    def test_envelope_manifest_and_reject_invalid(self):
        from fw.daily import DailyPack
        p = DailyPack("2026-11-27", "run-1")
        e = p.write_json("market/indices.json", "indices", {"market_status": None, "indices": [{"name": "上证", "price": 1.0}]},
                         name="indices", errors=["index_quotes: 超时"])
        self.assertEqual(e["status"], "partial")
        env = p.read("market/indices.json", envelope=True)
        self.assertEqual(env["schema"], "fw/indices")
        self.assertEqual(env["errors"][0]["item"], "index_quotes")
        with self.assertRaises(SC.SchemaError):
            p.write_json("market/bad.json", "indices", {"indices": "not a list"}, name="bad")
        self.assertNotIn("bad", p.manifest()["datasets"])
        p.write_md("news/flash.md", "- a", front={"count": 1}, name="news/flash")
        self.assertEqual(p.read_md("news/flash.md").strip(), "- a")
        from fw import jobs
        self.assertEqual(jobs.schema_selfcheck("2026-11-27")["bad"], [])

    def test_data_gate(self):
        from fw import compute
        from fw.daily import DailyPack
        p = DailyPack("2026-11-27", "run-1")
        with self.assertRaises(compute.DataNotReady):
            compute.data_gate("2026-11-27")
        for name in ("core_state", "risk_state", "levels", "limits"):
            p.mark(name, "ok", critical=True)
        p.write_json("account.json", "account", {"account": {"total_assets": 1.0}, "age_days": 2}, name="account")
        p.write_json("securities_index.json", "watchlist", {"rows": []}, name="securities", critical=True)
        p.mark("breadth", "failed", critical=False)
        g = compute.data_gate("2026-11-27")
        self.assertEqual(g["missing_critical"], [])
        self.assertIn("breadth", g["degraded"])
        self.assertTrue(p.manifest()["ready"])


class GuardTest(TempEnv):
    def setUp(self):
        super().setUp()
        self.seed_holding()   # premarket 的前置条件「台账有持仓」

    def guard(self, flow, sched, now, **kw):
        from fw.flows import common as G
        with mock.patch.object(G, "_scheduled_time", return_value=(sched, "rid")), \
             mock.patch.object(G.C, "now", return_value=now), \
             mock.patch.object(G, "is_trading_day", return_value=(True, "test")):
            return G.deadline_guard(flow, **kw)

    def t(self, s):
        return dt.datetime.fromisoformat(s).replace(tzinfo=C.TZ)

    def test_premarket_on_time_late_and_missed(self):
        g = self.guard("premarket", self.t("2026-11-27T06:30"), self.t("2026-11-27T06:31"))
        self.assertEqual((g.skip, g.late, g.trade_date), (False, False, "2026-11-27"))
        g = self.guard("premarket", self.t("2026-11-27T06:30"), self.t("2026-11-27T09:12"))
        self.assertEqual((g.skip, g.late), (False, True))
        g = self.guard("premarket", self.t("2026-11-27T06:30"), self.t("2026-11-27T10:01"))
        self.assertTrue(g.skip)
        g = self.guard("premarket", self.t("2026-11-26T06:30"), self.t("2026-11-27T06:35"))   # 昨天积压的运行
        self.assertTrue(g.skip)

    def test_intraday_grace(self):
        g = self.guard("intraday", self.t("2026-11-27T10:15"), self.t("2026-11-27T10:19"))
        self.assertEqual((g.skip, g.slot), (False, "10:15"))
        g = self.guard("intraday", self.t("2026-11-27T10:15"), self.t("2026-11-27T10:21"))
        self.assertTrue(g.skip)

    def test_premarket_dedup_after_completed(self):
        from fw.store import db, records
        with db.session() as conn:
            records.run_start(conn, "other", "premarket", "2026-11-27")
            records.run_end(conn, "other", "completed")
        g = self.guard("premarket", self.t("2026-11-27T06:30"), self.t("2026-11-27T08:41"))
        self.assertTrue(g.skip)
        self.assertIn("已完成", g.reason)

    def test_force(self):
        g = self.guard("premarket", self.t("2026-11-20T06:30"), self.t("2026-11-27T12:00"), trade_date="2026-11-20", force=True)
        self.assertFalse(g.skip)


class ResearchTest(TempEnv):
    def test_sources_and_audit(self):
        from fw.agent import research as R
        ok, bad = R.check_sources({"sources": [
            {"title": "a", "url": "https://www.cls.cn/detail/1", "published": "2026-11-27"},
            {"title": "b", "url": "https://www.gov.cn/x/202511/y", "published": "2025-11-20"},
            {"title": "c", "url": "https://random-blog.example.com/p", "published": "2026-11-27"}]}, "2026-11-27", 2)
        self.assertEqual([s["title"] for s in ok], ["a"])
        self.assertEqual([s["tags"] for s in bad], [["stale"], ["untrusted"]])
        lines = [json.dumps({"type": "item.completed", "item": {"type": "tool_call", "toolCall": {"name": n, "input": {}}}})
                 for n in ("web_search", "bash")]
        self.assertEqual([t["name"] for t in R.audit_stream(lines)["forbidden"]], ["bash"])

    def test_run_one_retry_then_ok(self):
        from fw.agent import research as R
        good = {"question": "q", "conclusion": "c", "evidence": ["e"],
                "sources": [{"title": "t", "url": "https://finance.sina.com.cn/a", "published": "2026-11-27"}]}
        calls = []

        def runner(cmd, cwd, timeout):
            calls.append(cmd)
            if len(calls) == 1:
                return 1, [json.dumps({"type": "exec.completed", "result": {"status": "failed",
                                                                          "error": {"code": "STRUCTURED_OUTPUT_INVALID"}}})]
            return 0, [json.dumps({"type": "item.completed", "item": {"type": "tool_call", "toolCall": {"name": "web_search"}}}),
                       json.dumps({"type": "exec.completed", "result": {"status": "succeeded", "output": json.dumps(good),
                                                                      "usage": {"totalTokens": 1000}}})]
        it = R.run_one({"id": "q1", "kind": "market_attribution", "question": "q", "window_days": 2}, "2026-11-27", {}, runner)
        self.assertEqual(it["status"], "ok")
        self.assertEqual(len(calls), 2)
        self.assertIn("--system-prompt-file", calls[0])

    def test_forbidden_tool_invalidates(self):
        from fw.agent import research as R

        def runner(cmd, cwd, timeout):
            return 0, [json.dumps({"type": "item.completed", "item": {"type": "tool_call", "toolCall": {"name": "write_file"}}})]
        it = R.run_one({"id": "q1", "kind": "event", "question": "q"}, "2026-11-27", {}, runner)
        self.assertEqual(it["status"], "invalid")
        self.assertTrue(it["forbidden"])


if __name__ == "__main__":
    unittest.main()
