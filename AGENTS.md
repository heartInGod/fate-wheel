# AGENTS.md · fate-wheel

给 AI Agent（人工开会话维护本项目时）的硬约定。系统设计见 `docs/refactor/agent_system_design.md`（后台进程形态见
`docs/refactor/single_process_daemon_design.md`），业务规则见 `docs/rules.md`，数据接口见 `docs/data_sources.md`，部署与运维见 `setup/README.md`。

## 运行环境

- 项目在 WSL：`/home/fox/projects/fate-wheel`；Windows 侧映射 `W:\home\fox\projects\fate-wheel`。
- 命令一律用包装命令 `fw <子命令>`（= 项目 `.venv` 下的 `python main.py <子命令>`，由 `setup/install.sh` 安装到 `~/.local/bin/fw`）。服务启停与控制台：`fw start|stop|view`。
- 后台是单进程 `fw-daemon`（systemd 服务；`src/fw/daemon.py`）：APScheduler 调度 + 作业执行 + 控制台网页 http://127.0.0.1:8765，
  运行状态全部在 `~/db/fate-wheel/fw.db`（`job_runs` / `job_steps` / `job_commands`）；看状态用 `fw ctl status`。控制台供人改配置、触发作业、暂停定时；Agent 改配置仍按下方「数据与文件约束」直接改文件。
- 盘中（9:15–15:05）不要重启后台（`fw start`、`setup/install.sh --systemd`、systemctl restart 都算）：会中断正在运行的时点。
- Windows 侧调用 WSL：`wsl.exe -e bash -lc '<命令>'`；开头的 `Failed to translate ...` 是噪音。复杂命令先写成脚本文件再执行。
- 文件读写用相对工作目录的**相对路径**（`data/report/x.md`）；`W:\...` 绝对路径会被工具拒绝。

## 代码结构

- 全部代码在 `src/fw/` 包内，模块之间用 `from fw.xxx import ...`；不要新增 `src/` 下的顶层目录或裸模块导入。
- 流程只做编排（`src/fw/flows/`：步骤表用 `runner.StepSpec` 表达依赖 / 重试 / 超时 / 并发闸），业务逻辑放在普通函数里（collectors / compute / agent / jobs），可脱离后台测试。
- JSON Schema 定义在 `setup/gen_schemas.py`，改后运行 `python3 setup/gen_schemas.py` 重新生成 `schemas/`（生成结果入 git）。
- 改代码后跑 `fw test`；改了流程代码或调度表（`src/fw/flows/schedule.py`）后要 `fw start` 重启后台才生效（盘中不要重启）。
- 后台是常驻进程：业务模块不要加没有过期时间的模块级缓存（旧系统每次运行是新进程，现在会跨运行、跨天存活）。
- 版本管理用 git：无用代码直接删除，不保留注释掉的旧实现或兼容层。

## 数据与文件约束

- 数据层与项目解耦：库在 `~/db/fate-wheel/fw.db`（`config/system.json` 的 `db_path`），技术日志在 `~/logs/fate-wheel/<YYYY-MM-DD>/`（`log_dir`），切分支、换 worktree 不影响；不要在项目里再建 `logs/` 或 `data/fw.db`。
- 台账（持仓、账户、成交、自选股）唯一真源是 `fw.db`（SQLite），不再有台账 CSV：只经 `fw record-op`、`fw store holding|account|op ...`、`fw cand add|rm`（手工候选名单）或代码里的 `fw.store.ledger` 写入，不要直接改库、不要新建 CSV 存服务端数据；`thesis.json` 只经 `fw thesis ...` 写。人要看表格用 `fw store export-csv` 导出只读副本。
- 人维护的规则参数：`data/config/*`（含 `rules_params.json`）——Agent 不改；`data/derived/rules_auto.json`、`core_auto.json` 由 `calibrate` / `core review` 生成，不手改。
- 业务日志 `data/report/yyyyMMdd.md` **只追加**，不改已有内容。
- 缺口指标不臆造：接口不可用时写明「接口不可用」，不要填猜测值。
- 密钥只放 `~/.config/fate-wheel/env`（权限 600），不进项目、不进日志、不在对话里输出。

## 通知

- 统一走 `fw notify`，渠道在 `config/notify.json`（当前 `feishu`）。**只发总结正文，不发文件附件**。
- 发送失败不反复重试，在日志注明「通知未发送（原因）」。
