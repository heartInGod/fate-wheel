# fate-wheel：部署与运维

方案见 `docs/refactor/agent_system_design.md`（业务）与 `docs/refactor/single_process_daemon_design.md`（单进程后台）。本目录：`install.sh`（安装）、`systemd/fw-daemon.service`（服务单元）、
`llm_from_mcode.py` / `llm_ping.py`（LLM 配置与连通性）、`gen_schemas.py`（生成 `schemas/`）、`validate_flows.sh`（隔离环境实跑）、`wechat_bridge/`（微信通知桥接，可选）。

## 1. 运行模式（`config/system.json`）

| 字段 | 取值 | 说明 |
|---|---|---|
| `mode` | `live`（当前）/ `shadow` | live：发通知、写 `data/report/`、调用 `fw thesis` 应用前提/定位更新、收盘跑 evaluate/calibrate/console、周报跑 core review。shadow：业务日志写 `data/shadow/`、通知只记库、不写任何线上文件（用于改造后的并行验证） |
| `db_path` | `data/fw.db` | SQLite 主库：持仓、账户、成交、自选股的**唯一真源**（不再有 CSV 台账），另含决策、建议、运行记录（`job_runs` / `job_steps`）、命令队列等系统数据。迁移到新机器只需拷贝这个文件（建议先 `fw store backup` 取一致快照） |
| `web` | `{"host": "127.0.0.1", "port": 8765}` | 控制台监听地址，只允许本机 |
| `daemon` | `{"threads": 6, "lookback_hours": 24, "poll_seconds": 1.0}` | 后台线程池大小、启动补偿回看小时数、命令队列轮询间隔 |

`mode` 等改动下次运行生效；`web` / `daemon` 改动需 `fw start` 重启后台。

## 2. 安装

```bash
# 1) LLM 配置（只放在这个文件里，权限 600；不要写进项目）
#    当前机器：主模型从 MiniMax Code 配置（custom_provider.mafia-anthropic）复制，claude-opus-5-5
python3 setup/llm_from_mcode.py      # 只打印 Key 长度；MCode 里换 Key 后重新执行（只替换 FW_LLM_* 行，其余行保留）
.venv/bin/python setup/llm_ping.py   # failover.chain 里的每个模型各发一次最小请求（也可指定：llm_ping.py fallback）

#    手工配置时的格式：
#    FW_LLM_BASE_URL=...  FW_LLM_MODEL=...  FW_LLM_API_KEY=...
#    FW_LLM_HEADERS=Name: value;Name2: value2     （可选；不要用 JSON：systemd 会剥掉双引号）

# 1b) GPT 兜底（config/llm.json 的 fallback，provider=codex_sub；主模型网络异常时调用级自动切换，见 fw/llm/failover.py）
#    用 ChatGPT 订阅登录态（不用 API Key），登录一次即可；凭据在 ~/.codex/auth.json，不要复制到别处
HTTPS_PROXY=http://$(ip route show default | awk '{print $3}'):7897 codex login --device-auth   # codex 命令由 install.sh 链到 ~/.local/bin；按提示在浏览器输入设备码
#    代理只给 codex 子进程用（不要设全局 HTTPS_PROXY，会把国内数据源也带上代理）；{wsl_host} 自动替换为 Windows 主机 IP：
#    FW_CODEX_PROXY=http://{wsl_host}:7897      （Windows 代理需开「允许局域网连接」）

# 2) 安装：环境、fw 命令、数据库迁移与导入对账、systemd 服务 fw-daemon（同时停用旧的 Prefect 三服务）
bash setup/install.sh --systemd      # 需要 /etc/wsl.conf 里 [boot] systemd=true；盘中不要执行
```

env 文件每次运行时重新读取，改完不用重启服务。每日 LLM 金额上限当前不设（`config/llm.json` 的 `budget.daily_usd=null`），单次调用和单次决策循环仍有 token 上限。

## 3. 日常

| 做什么 | 命令 |
|---|---|
| 启动 / 重启后台 | `fw start`（重启 systemd 服务 `fw-daemon` 并等 `/api/health` 通过；会中断正在运行的作业，下次启动自动标记崩溃并在截止时间内补跑） |
| 关闭后台 | `fw stop` |
| 打开控制台 | `fw view`（打开 http://127.0.0.1:8765/web/console.html；数据由后台的 `/api/console/*` 接口按请求读取） |
| 改配置 / 触发作业 / 暂停定时 | 控制台「系统配置」「服务运维」页签，见下文 |
| 今天跑得怎样 | `fw ctl status`（只读 fw.db：运行与未完成步骤、下次触发、暂停开关、后台心跳、最近命令） |
| 当天决策与校验结果 | `fw ctl decisions [--date D]` |
| LLM 用量 | `fw ctl llm [--date D]` |
| 手动触发 | `fw ctl run premarket [--date D] [--force] [--no-llm] [--wait]`：写命令队列，后台一秒内执行；同名作业正在跑时被拒绝。`--local` 在当前进程直接跑（排障，不经后台） |
| 暂停 / 恢复定时 | `fw ctl pause intraday` / `fw ctl resume intraday`（后台不在线时下次启动生效；暂停的作业也不做启动补偿） |
| 单步排障 | `fw step overnight\|archives\|main\|compute\|gate\|context\|research\|decide\|intraday\|review --date D` |
| 台账（fw.db） | 记成交 `fw record-op 买入 600353 500 19.80 [--note 理由] [--force]`；持仓快照 `fw store holding set 600353 --shares 3000 --available 1500 --cost 19.8 --base-date 2026-11-30`（新建另加 `--name` `--market`）、清仓 `fw store holding rm 600353`、查看 `fw store holding list`；账户 `fw store account set 总资产 --cash 现金 --mv 市值`；手工候选名单（总是显示在控制台候选区）`fw cand add 603078 600667`、`fw cand rm 603078`、`fw cand list`，控制台「股市追踪」页上方也能直接加入 / 移出；`fw store status\|reconcile\|backup`；人看的 CSV 副本 `fw store export-csv` |
| 持仓前提 | `fw thesis list\|check\|propose\|contract ...` |
| 系统日志 | `fw logs tail 50`；调度说明 `logs/<日>/sched.log`；服务日志 `journalctl -u fw-daemon -n 100` |
| 前台排障 | `fw web`（就是后台本体，Ctrl+C 停止；不能与 systemd 的 fw-daemon 同时运行，端口冲突） |

### 控制台（后台内的网页服务）

`fw-daemon` 进程内的 FastAPI 服务，地址在 `config/system.json` 的 `web`（默认 `127.0.0.1:8765`，只监听本机）。

- **数据接口**：`GET /api/console/<portfolio|watch|core|logs|operations>`，每次请求现读本地数据（见 `web/README.md`）；`GET /api/health` 存活检查。
- **服务运维**（`#service`）：后台状态（pid、启动时间、启动补偿）、调度表（下次触发 / 已暂停 / 运行中，带暂停 / 恢复按钮）、今天的运行（触发来源、步骤完成数与未完成步骤的原因）；手动触发（等同 `fw ctl run`，带守卫；勾选「强制」才加 `--force`），提交后轮询命令结果。
- **系统配置**（`#settings/<名称>`）：运行配置 `config/{system,llm,notify,guards,holidays}.json`、规则参数 `data/config/{rules_params,risk_policy,policy_signals,core_sleeves}.json`、选股与信号 `signals/{universe,registry}.json`。保存时依次做 JSON 解析 → 按文件校验（守卫规则可加载、休市日为有效日期、两仓 `budget_frac` 之和 ≤ 1、`sleeve_slots` 之和等于 `watch_size`、信号注册表可加载且分析器文件存在等）→ 旧版本备份到 `~/.fate-wheel/backup/config/` → 原子写入，并记入系统日志（logger=config）。打开后文件被别处改过则拒绝保存。密钥类字段显示为 `••••••`，原样保存时保留原值。改动下次运行生效（`web` / `daemon` 需重启后台）。
- 写操作要求请求头 `X-FW-Console: 1` 且 Host 为 localhost / 127.0.0.1，防止其他网页跨站调用。

重启 / 停止后台会中断正在运行的作业。下次启动时：上次留下的「运行中」记录标为 `crashed`；每个作业回看 24 小时内最后一个计划时点，没有运行记录或已崩溃就补跑一次（守卫决定是否已过截止时间）；盘前若准备阶段已完成，只补跑决策阶段。`setup/install.sh --systemd` 也会重启后台，盘中不要执行。

## 4. 调度（`src/fw/flows/schedule.py`，改了要重启后台）

| 作业 | cron（Asia/Shanghai） | 截止时间 |
|---|---|---|
| premarket | 工作日 06:30（决策不早于 08:45） | 10:00 |
| premarket_watchdog | 工作日 08:40：当天没有盘前运行记录（running / completed）就往命令队列放一条盘前运行 | 09:20 |
| intraday | 9:30–11:30、13:00–15:00 每 15 分钟，共 18 个时点；每个时点都调用模型 | 计划时间后 5 分钟（作业超时 840 秒） |
| close | 工作日 15:05 | 次日 06:00 |
| weekly | 工作日 17:00，只在本周最后一个交易日执行 | 次日 06:00 |
| stock_selection | 每周六 10:00，业务日期为上一交易日 | 当天 23:59 |
| maintenance | 每天 20:00 | 当天 23:59 |

- 守卫规则全部在 `config/guards.json`：每个作业依次检查 calendar → trade_date → window → dedup → precondition，任一不通过即跳过，各项结果写进 `job_runs.summary`；`--force` 只放行该作业 `force` 列表里的项。文件写错时作业直接报错并告警，不静默放行。
- 同名作业同一时间只跑一个：定时到点时上一个还没结束就丢弃本次触发（记入 sched.log），手动触发直接拒绝。
- 后台在运行但事件循环被卡住或机器睡眠后恢复：迟到宽限（按截止时间推导）内补跑一次；后台不在运行期间错过的时点由启动补偿处理（见上），只补最近一个。
- 节假日：`config/holidays.json` 的 `closed` 列表由人维护；09:30 之后的运行另外查 `market_status`（开盘前指数行情还是上一交易日的，不能用来判断休市）。

## 5. 验证

- 单元测试：`fw test`（离线）。
- `setup/validate_flows.sh`：在隔离环境（`FW_SYSTEM_CONFIG=cache/fw_test/system.json`，数据与库写 `cache/fw_test/`）用 `--local` 实跑 premarket、intraday 和守卫跳过，并打印每次运行的步骤明细。不经后台、不占端口，正式服务运行时也可以执行（会真实联网采集）。
- 隔离环境起一个完整后台：在 `cache/fw_test/system.json` 里把 `web.port` 改成别的端口（如 8799），再 `FW_SYSTEM_CONFIG=$PWD/cache/fw_test/system.json fw web`。
