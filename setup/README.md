# fate-wheel：部署与运维

方案见 `docs/refactor/agent_system_design.md`。本目录：`install.sh`（安装）、`systemd/`（服务单元）、
`llm_from_mcode.py` / `llm_ping.py`（LLM 配置与连通性）、`gen_schemas.py`（生成 `schemas/`）、`validate_flows.sh`（隔离环境实跑）、`wechat_bridge/`（微信通知桥接，可选）。

## 1. 运行模式（`config/system.json`）

| 字段 | 取值 | 说明 |
|---|---|---|
| `mode` | `live`（当前）/ `shadow` | live：发通知、写 `data/report/`、调用 `fw thesis` 应用前提/定位更新、收盘跑 evaluate/calibrate/console、周报跑 core review。shadow：业务日志写 `data/shadow/`、通知只记库、不写任何线上文件（用于改造后的并行验证） |
| `ledger_source` | `csv`（当前）/ `sqlite` | csv：台账以 `data/portfolio/*.csv` 为真源，每次 flow 开始自动同步进 `data/fw.db`。sqlite：改用 `fw store op add` / `account set` 录入，CSV 由 `fw store export-csv` 生成只读副本（`fw.sources.holdings` 已带钩子） |

改 `mode` 后运行 `fw flows deploy`（部署 tags 随之变化）。

## 2. 安装

```bash
# 1) LLM 配置（只放在这个文件里，权限 600；不要写进项目）
#    当前机器：从 MiniMax Code 配置（custom_provider.mafia-anthropic）复制，默认 claude-opus-5-5、备用 claude-sonnet-5-5
python3 setup/llm_from_mcode.py      # 只打印 Key 长度；MCode 里换 Key 后重新执行
.venv/bin/python setup/llm_ping.py   # 默认 / 备用模型各发一次最小请求

#    手工配置时的格式：
#    FW_LLM_BASE_URL=...  FW_LLM_MODEL=...  FW_LLM_API_KEY=...
#    FW_LLM_HEADERS=Name: value;Name2: value2     （可选；不要用 JSON：systemd 会剥掉双引号）
#    FW_LLM_FALLBACK_PROVIDER / _BASE_URL / _MODEL / _KEY / _HEADERS   （可选，Prefect 重试 decide 时切换）

# 2) 安装：环境、fw 命令、数据库导入与对账、Prefect server、work pool、全局并发 net=1、注册部署
bash setup/install.sh --systemd      # 需要 /etc/wsl.conf 里 [boot] systemd=true
```

env 文件每次 flow 运行时重新读取，改完不用重启服务。每日 LLM 金额上限当前不设（`config/llm.json` 的 `budget.daily_usd=null`），单次调用和单次决策循环仍有 token 上限。

## 3. 日常

| 做什么 | 命令 |
|---|---|
| 启动 / 重启服务 | `fate-wheel start`（server、worker 都没运行就启动，否则先 server 后 worker 依次重启并等健康检查；会中断正在运行的 flow） |
| 关闭服务 | `fate-wheel stop`（先停 worker 再停 server） |
| 打开控制台 | `fate-wheel view [--no-refresh]`（默认先 `fw console` 用本地缓存刷新数据，再用 Windows 默认浏览器打开 `web/console.html`） |
| 今天跑得怎样 | `fw ctl status` |
| 当天决策与校验结果 | `fw ctl decisions [--date D]` |
| LLM 用量 | `fw ctl llm [--date D]` |
| 手动触发 | `fw ctl run premarket [--date D] [--force] [--no-llm] [--local]`（`--local` 不经 worker） |
| 暂停 / 恢复定时 | `fw ctl pause intraday` / `fw ctl resume intraday` |
| 单步排障 | `fw step overnight\|archives\|main\|compute\|gate\|context\|research\|decide\|intraday\|review --date D` |
| 台账 | `fw store status\|import\|reconcile\|export-csv\|backup`；记成交 `fw record-op 买入 600353 500 19.80` |
| 持仓前提 | `fw thesis list\|check\|propose\|contract ...` |
| 系统日志 | `fw logs tail 50`；服务日志 `journalctl -u fw-prefect-worker -n 100` |
| Prefect 界面 | http://127.0.0.1:4200 |

## 4. 调度（`src/fw/flows/deployments.py`）

| deployment | cron（Asia/Shanghai） | 截止时间 |
|---|---|---|
| premarket | 工作日 06:30（决策不早于 08:45） | 10:00 |
| premarket_watchdog | 工作日 08:40：当天没有盘前运行记录（running / completed）就补触发一次 | 09:20 |
| intraday | 9:30–11:30、13:00–15:00 每 15 分钟，共 17 个时点；每个时点都调用模型 | 计划时间后 5 分钟（flow 超时 840 秒） |
| close | 工作日 15:05 | 次日 06:00 |
| weekly | 工作日 17:00，只在本周最后一个交易日执行 | 次日 06:00 |
| stock_selection | 每周六 10:00，业务日期为上一交易日 | 当天 23:59 |
| maintenance | 每天 20:00 | 当天 23:59 |

- 守卫规则全部在 `config/guards.json`：每个 flow 依次检查 calendar → trade_date → window → dedup → precondition，任一不通过即跳过，各项结果写进 `job_runs.summary`；`--force` 只放行该 flow `force` 列表里的项。文件写错时 flow 直接报错，不静默放行。

- 每个 deployment 同一时间只允许一个运行，新运行到点时上一个未结束则取消新的（CANCEL_NEW）。
- worker 掉线期间错过的时点，恢复后会**全部补跑**（实测见方案附录 D.2）；每个 flow 第一步的截止时间守卫会跳过已过期的时点。
- 节假日：`config/holidays.json` 的 `closed` 列表由人维护；09:30 之后的运行另外查 `market_status`（开盘前指数行情还是上一交易日的，不能用来判断休市）。

## 5. 验证

- 单元测试：`fw test`（离线）。
- `setup/validate_flows.sh`：在隔离的 Prefect 环境（`PREFECT_HOME=~/.fate-wheel/prefect-test`，数据写 `cache/fw_test/`）实跑 premarket、intraday 和守卫跳过。它同样监听 4200 端口：**正式服务运行时不要执行**，需要时先 `sudo systemctl stop fw-prefect-worker fw-prefect-server`。
- 不想动正式服务时，可直接本地实跑：`FW_SYSTEM_CONFIG=$PWD/cache/fw_test/system.json fw ctl run premarket --date D --force --no-llm --local`。
