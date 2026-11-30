"""fw 后台系统单元测试（离线：不联网、不依赖 Prefect；系统 python3 与 .venv 都能跑）。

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
        cfg = {"mode": "shadow", "ledger_source": "csv", "daily_dir": os.path.join(self.tmp, "daily"),
               "shadow_dir": os.path.join(self.tmp, "shadow"), "db_path": os.path.join(self.tmp, "fw.db")}
        self.cfg_path = os.path.join(self.tmp, "system.json")
        with open(self.cfg_path, "w", encoding="utf-8") as f:
            json.dump(cfg, f)
        self._old = {k: os.environ.get(k) for k in ("FW_SYSTEM_CONFIG", "FW_DB")}
        os.environ["FW_SYSTEM_CONFIG"] = self.cfg_path
        os.environ.pop("FW_DB", None)

    def tearDown(self):
        import shutil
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
