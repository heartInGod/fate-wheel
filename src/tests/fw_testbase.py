"""fw 后台系统单元测试（离线：不联网、不启动 systemd 服务；系统 python3 与 .venv 都能跑）。

每个用例用临时目录作为 daily_dir / shadow_dir / fw.db，不碰线上数据。
"""
import json
import os
import sys
import tempfile
import unittest

_SRC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _SRC)
import fw  # noqa: E402,F401


class TempEnv(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="fwtest_")
        cfg = {"mode": "shadow", "daily_dir": os.path.join(self.tmp, "daily"),
               "shadow_dir": os.path.join(self.tmp, "shadow"), "db_path": os.path.join(self.tmp, "fw.db"),
               "log_dir": os.path.join(self.tmp, "logs")}
        self.cfg_path = os.path.join(self.tmp, "system.json")
        with open(self.cfg_path, "w", encoding="utf-8") as f:
            json.dump(cfg, f)
        self._old = {k: os.environ.get(k) for k in ("FW_SYSTEM_CONFIG", "FW_DB")}
        os.environ["FW_SYSTEM_CONFIG"] = self.cfg_path
        os.environ.pop("FW_DB", None)
        from pathlib import Path
        from fw.util import logroll
        self._logs = logroll.SYS_LOGS
        logroll.SYS_LOGS = Path(self.tmp) / "logs"   # sched.log 等按天日志写临时目录，不混进线上 logs/

    def tearDown(self):
        import shutil
        from fw.util import logroll
        logroll.SYS_LOGS = self._logs
        for k, v in self._old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(self.tmp, ignore_errors=True)

    def set_cfg(self, **kw):
        with open(self.cfg_path, encoding="utf-8") as f:
            cfg = json.load(f)
        cfg.update(kw)
        with open(self.cfg_path, "w", encoding="utf-8") as f:
            json.dump(cfg, f)

    def seed_holding(self, code="600353", shares=1000, **kw):
        """在临时 fw.db 里放一只持仓（「台账有持仓」之类的前置条件需要）。"""
        from fw.store import db, ledger
        with db.session() as conn:
            return ledger.set_holding(conn, code, shares=shares, by="test", **kw)
