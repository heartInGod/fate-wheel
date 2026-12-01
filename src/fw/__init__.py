"""fate-wheel：A 股/港股持仓分析与决策系统（设计见 docs/refactor/agent_system_design.md）。

分层：
  fw.sources     数据接口（行情、公告、资金、新闻、台账读取 ...）
  fw.engine      规则与估值引擎（点位信号、长线估值、组合风险、评估与校准）
  fw.store       SQLite 台账（持仓 / 账户 / 成交 / 自选股的唯一真源）与系统数据（~/db/fate-wheel/fw.db）
  fw.daily       每日数据包：JSON 信封 + JSON Schema 校验 + manifest + Markdown
  fw.collectors  L1 采集（调用 fw.sources，只做规范化与落盘）
  fw.compute     L2 计算（只输出事实、状态、上限、证据，不输出动作）
  fw.llm         直接调用模型 API；fw/turn JSON 循环；只读函数注册表
  fw.agent       上下文包、校验器、渲染、决策任务、联网检索作业
  fw.flows       编排：调度表 schedule、Runner（依赖 / 重试 / 超时 / 并发闸）、各流程
  fw.daemon      单进程后台 fw-daemon（APScheduler 调度 + 命令队列 fw.control + 控制台网页 fw.webapp）
  fw.notify      通知出口（飞书 / 微信）    fw.console    控制台数据（经后台 /api/console/* 提供）
  fw.tools       台账录入工具（record_op 记成交、thesis_cli 维护前提）
  fw.util        日志滚动、数据归档路径、经验文档

统一入口：项目根的 main.py（把 src/ 加入 sys.path 后按子命令分发）。
"""
__version__ = "0.2.0"
