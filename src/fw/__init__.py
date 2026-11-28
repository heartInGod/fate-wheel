"""fate-wheel 后台 Agent 系统（docs/refactor/agent_system_design.md）。

分层：
  fw.store       SQLite 台账与系统数据（data/fw.db）
  fw.daily       每日数据包：JSON 信封 + JSON Schema 校验 + manifest + Markdown
  fw.collectors  L1 采集（复用 src/datasources/，只做规范化与落盘）
  fw.compute     L2 计算（只输出事实、状态、上限、证据，不输出动作）
  fw.llm         直接调用模型 API；fw/turn JSON 循环；只读函数注册表
  fw.agent       上下文包、校验器、渲染、决策任务、联网检索作业
  fw.flows       Prefect 3 编排（五个 flow + deployments）

导入本包会把 src/ 下的旧代码目录加入 sys.path，旧模块（signals_engine、core_value、
datasources ...）可以按原来的裸模块名导入。
"""
import os
import sys

_SRC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for _p in (os.path.join(_SRC, "common"), _SRC):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import paths  # noqa: E402,F401  触发 setup_sys_path()

__version__ = "0.1.0"
