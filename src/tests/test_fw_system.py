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
    def test_import_idempotent_and_export_roundtrip(self):
        from fw.store import db, ledger
        r1 = ledger.import_all(by="test")
        r2 = ledger.import_all(by="test")
        self.assertEqual(r2["operations_added"], 0)
        self.assertEqual(r2["signal_events_added"], 0)
        self.assertEqual(r1["holdings"], r2["holdings"])
        out = ledger.export_csv(os.path.join(self.tmp, "exp"))
        import csv

        def norm(p):
            rows = []
            for row in csv.reader(open(p, encoding="utf-8-sig")):
                rows.append([str(float(x.replace(",", ""))) if x.replace(".", "", 1).replace("-", "", 1).isdigit() else x.strip()
                             for x in row])
            return rows
        for p in out:
            self.assertEqual(norm(p), norm(getattr(ledger, os.path.basename(p).split(".")[0].upper() + "_CSV")),
                             os.path.basename(p))
        with db.session() as conn:
            n_files = len([f for f in os.listdir(db.MIGRATIONS_DIR) if f.endswith(".sql")])
            self.assertEqual(conn.execute("select count(*) from schema_migrations").fetchone()[0], n_files)

    def test_sqlite_mode_reads_same_as_csv_and_add_operation(self):
        from fw.sources.holdings import holdings
        from fw.store import db, ledger
        ledger.import_all(by="test")
        csv_rows = holdings(derive=False)
        self.set_cfg(ledger_source="sqlite")
        db_rows = ledger.holdings_rows(derive=False)
        keys = ("code", "shares", "available", "cost", "stance", "base_date")
        self.assertEqual([tuple(h[k] for k in keys) for h in db_rows], [tuple(h[k] for k in keys) for h in csv_rows])
        code = db_rows[0]["code"]
        with db.session() as conn:
            with self.assertRaises(ValueError):
                ledger.add_operation(conn, trade_date="2026-11-27", side="sell", code=code, qty=10 ** 9, price=1.0)
            with self.assertRaises(ValueError):
                ledger.add_operation(conn, trade_date="2026-11-27", side="buy", code=code, qty=-1, price=1.0)
            rid = ledger.add_operation(conn, trade_date="2026-11-27", side="buy", code=code, qty=100, price=1.0, note="test")
            self.assertTrue(rid)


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
