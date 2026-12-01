"""控制台网页服务：配置校验 / 备份 / 脱敏，以及 HTTP 层的本机与请求头限制。"""
import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from fw import common as C  # noqa: E402
from fw import webapp as W  # noqa: E402


class ConfigSaveTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.files = {}
        for name in ("guards", "notify", "rules_params", "holidays"):
            src = os.path.join(C.ROOT, W.BY_NAME[name]["path"])
            dst = os.path.join(self.tmp, os.path.basename(src))
            if name == "rules_params" and not os.path.exists(src):   # data/ 不入库：没有就造一份最小的
                json.dump({"sleeves": {"core": {"budget_frac": 0.5}, "trade": {"budget_frac": 0.5}}}, open(dst, "w"))
            else:
                shutil.copy(src, dst)
            self.files[name] = dst
        by = {k: dict(v, path=self.files.get(k, v["path"])) for k, v in W.BY_NAME.items()}   # 绝对路径：join(ROOT, abs) == abs
        self.ps = [mock.patch.object(W, "BY_NAME", by), mock.patch.object(W, "BACKUP_DIR", os.path.join(self.tmp, "bak")),
                   mock.patch.object(W, "_log", return_value=mock.MagicMock())]
        for p in self.ps:
            p.start()

    def tearDown(self):
        for p in reversed(self.ps):
            p.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def doc(self, name):
        return json.load(open(self.files[name], encoding="utf-8"))

    def test_invalid_guards_rejected_file_untouched(self):
        before = open(self.files["guards"], encoding="utf-8").read()
        d = self.doc("guards")
        d["premarket"]["calendar"] = "weekday"
        with self.assertRaises(ValueError) as cm:
            W.save_config("guards", json.dumps(d))
        self.assertIn("校验未通过", str(cm.exception))
        self.assertEqual(open(self.files["guards"], encoding="utf-8").read(), before)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "bak")))

    def test_valid_save_backs_up(self):
        d = self.doc("holidays")
        d["closed"] = sorted(set(d.get("closed") or []) | {"2027-01-01"})
        r = W.save_config("holidays", json.dumps(d))
        self.assertTrue(r["saved"])
        self.assertEqual(r["changed"], ["closed"])
        self.assertTrue(os.path.exists(r["backup"]))
        self.assertIn("2027-01-01", self.doc("holidays")["closed"])
        self.assertFalse(W.save_config("holidays", json.dumps(d))["saved"])          # 再存一次：没有变化

    def test_bad_json_and_dates(self):
        with self.assertRaises(ValueError) as cm:
            W.save_config("holidays", "{bad")
        self.assertIn("JSON 格式错误", str(cm.exception))
        with self.assertRaises(ValueError):
            W.save_config("holidays", json.dumps({"closed": ["2027/1/1"]}))
        with self.assertRaises(ValueError):
            W.save_config("holidays", json.dumps({"closed": ["2026-13-01"]}))         # 格式对但日期不存在

    def test_secret_masked_and_preserved(self):
        d = self.doc("notify")
        d.setdefault("wechat", {})["token"] = "real-secret"
        json.dump(d, open(self.files["notify"], "w", encoding="utf-8"))
        shown = W.read_config("notify")
        self.assertNotIn("real-secret", shown["text"])
        edited = json.loads(shown["text"])
        edited["channel"] = "wechat"
        W.save_config("notify", json.dumps(edited))
        after = self.doc("notify")
        self.assertEqual(after["wechat"]["token"], "real-secret")                   # 占位符原样回传 → 保留原值
        self.assertEqual(after["channel"], "wechat")

    def test_rules_budget_sum(self):
        d = self.doc("rules_params")
        d["sleeves"]["core"]["budget_frac"] = 0.7
        d["sleeves"]["trade"]["budget_frac"] = 0.5
        with self.assertRaises(ValueError) as cm:
            W.save_config("rules_params", json.dumps(d))
        self.assertIn("超过 1", str(cm.exception))

    def test_stale_mtime(self):
        d = self.doc("holidays")
        with self.assertRaises(ValueError) as cm:
            W.save_config("holidays", json.dumps(d), mtime=1)
        self.assertIn("被改过", str(cm.exception))


class HttpGuardTest(unittest.TestCase):
    """真实起一个 uvicorn（后台线程、随机端口）跑 create_app()，测本机 / 请求头限制、静态目录、命令接口。"""

    @classmethod
    def setUpClass(cls):
        import socket
        import time
        import uvicorn
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        cls.port = s.getsockname()[1]
        s.close()
        cls.server = uvicorn.Server(uvicorn.Config(W.create_app(), host="127.0.0.1", port=cls.port, log_level="error",
                                                   access_log=False, lifespan="off"))
        cls.thread = threading.Thread(target=cls.server.run, daemon=True)
        cls.thread.start()
        for _ in range(100):
            if cls.server.started:
                break
            time.sleep(0.05)

    @classmethod
    def tearDownClass(cls):
        cls.server.should_exit = True
        cls.thread.join(5)

    def req(self, method, path, headers=None, body=None):
        r = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", method=method, headers=headers or {},
                                   data=None if body is None else json.dumps(body).encode())
        try:
            with urllib.request.urlopen(r, timeout=10) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    def test_read_and_guards(self):
        code, body = self.req("GET", "/api/configs")
        self.assertEqual(code, 200)
        self.assertIn("guards", [c["name"] for c in json.loads(body)])
        self.assertEqual(self.req("GET", "/api/health")[0], 200)
        self.assertEqual(self.req("PUT", "/api/config?name=holidays", body={"text": "{}"})[0], 403)          # 缺请求头
        self.assertEqual(self.req("POST", "/api/pause", headers={"X-FW-Console": "1", "Host": "evil.example"},
                                  body={"flow": "weekly"})[0], 403)
        self.assertEqual(self.req("GET", "/api/configs", headers={"Host": "evil.example:8765"})[0], 403)    # DNS 重绑定
        self.assertIn(self.req("GET", "/web/../config/system.json")[0], (403, 404))                         # 不出 web/ 目录
        self.assertIn(self.req("GET", "/web/%2e%2e/config/system.json")[0], (403, 404))
        self.assertEqual(self.req("GET", "/web/console.html")[0], 200)
        self.assertEqual(self.req("GET", "/data/fw.db")[0], 404)
        self.assertEqual(self.req("POST", "/api/run", headers={"X-FW-Console": "1"}, body={"flow": "rm"})[0], 400)
        self.assertEqual(self.req("POST", "/api/restart", headers={"X-FW-Console": "1"}, body={})[0], 404)   # 不再有重启接口
        self.assertEqual(self.req("GET", "/data/derived/console.js")[0], 404)                                # 不再有静态数据文件

    def test_run_writes_command_queue(self):
        from fw import control
        with mock.patch.object(control, "enqueue", return_value=42) as enq, mock.patch.object(W, "_log"), \
             mock.patch.object(control, "wait", return_value={"status": "failed", "error": "intraday 正在运行"}):
            code, body = self.req("POST", "/api/run", headers={"X-FW-Console": "1"},
                                  body={"flow": "intraday", "date": "2026-11-27", "slot": "10:15", "no_llm": True})
        self.assertEqual(code, 400)
        self.assertIn("后台拒绝", json.loads(body)["error"])
        self.assertEqual(enq.call_args.args, ("intraday", "run", {"trigger": "console", "trade_date": "2026-11-27",
                                                                 "slot": "10:15", "decide_llm": False}))
        with mock.patch.object(control, "enqueue", return_value=43), mock.patch.object(W, "_log"), \
             mock.patch.object(control, "wait", return_value={"status": "running", "error": None}):
            code, body = self.req("POST", "/api/run", headers={"X-FW-Console": "1"}, body={"flow": "close"})
        self.assertEqual((code, json.loads(body)["command_id"]), (200, 43))

    def test_console_sections_and_etag(self):
        from fw import console as K
        fake = {"portfolio": lambda: {"stocks": [{"code": "600000"}], "account": {}},
                "watch": lambda: {"watch": []}, "core": lambda: {"core": None},
                "logs": lambda: {"logs": [], "alerts": []}, "operations": lambda: {"operations": []}}
        with mock.patch.dict(K.SECTIONS, fake, clear=True):
            for name in fake:
                code, body = self.req("GET", f"/api/console/{name}")
                self.assertEqual(code, 200, name)
                self.assertEqual(json.loads(body), fake[name]())
            r = urllib.request.urlopen(f"http://127.0.0.1:{self.port}/api/console/portfolio", timeout=10)
            tag = r.headers["ETag"]
            self.assertEqual(self.req("GET", "/api/console/portfolio", headers={"If-None-Match": tag})[0], 304)
            fake["portfolio"] = lambda: {"stocks": [], "account": {}}
            with mock.patch.dict(K.SECTIONS, fake):
                self.assertEqual(self.req("GET", "/api/console/portfolio", headers={"If-None-Match": tag})[0], 200)
            self.assertEqual(self.req("GET", "/api/console/nope")[0], 404)

    def test_advice_read_api(self):
        from fw import advices
        from fw import console as K
        self.assertEqual(self.req("POST", "/api/advices/read", body={"code": "600410", "action": "buy"})[0], 403)   # 缺请求头
        with mock.patch.object(advices, "set_read", return_value={"items": [], "unread": 0, "read": 1}) as sr:
            code, body = self.req("POST", "/api/advices/read", headers={"X-FW-Console": "1"},
                                  body={"code": "600410", "action": "buy", "read": True})
            self.assertEqual((code, json.loads(body)["read"]), (200, 1))
            self.assertEqual(sr.call_args.args, ("600410", "buy"))
            self.assertEqual(sr.call_args.kwargs["read"], True)
            self.req("POST", "/api/advices/read", headers={"X-FW-Console": "1"}, body={"code": "600410", "read": False})
            self.assertEqual(sr.call_args.args, ("600410", None))
            self.assertEqual(sr.call_args.kwargs["read"], False)
        with mock.patch.object(advices, "set_read", side_effect=ValueError("动作只能是买入 / 卖出 / 做T")):
            code, body = self.req("POST", "/api/advices/read", headers={"X-FW-Console": "1"}, body={"code": "600410", "action": "hold"})
        self.assertEqual(code, 400)
        self.assertIn("动作只能是", json.loads(body)["error"])
        with mock.patch.object(advices, "rows", side_effect=RuntimeError("db")):        # 读失败不拖垮总览
            r = K.load_advices()
        self.assertEqual((r["items"], r["error"][:8]), ([], "读取个股建议失败"))


if __name__ == "__main__":
    unittest.main()
