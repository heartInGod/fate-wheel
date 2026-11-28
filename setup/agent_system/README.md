# fate-wheel 后台 Agent 系统：部署与使用

方案见 `docs/refactor/agent_system_design.md`。本目录是安装、验证脚本与 systemd 单元。

## 1. 现在的状态：影子模式

`config/system.json` 默认 `"mode": "shadow"`、`"ledger_source": "csv"`。影子模式下新系统会完整运行，但做了以下隔离，旧的 MiniMax 定时任务照常工作，两套系统互不干扰：

| 项 | 影子期行为 |
|---|---|
| 台账 | 继续人工改 `data/portfolio/*.csv`。每次 flow 开始时自动同步进 `data/fw.db`（幂等），新系统**不写** CSV |
| 公告/资料档案 | 写入 `data/shadow/archive/`（首次运行时从线上目录复制一份），不影响旧任务的「新增公告」 |
| 快照缓存 | 不写 `cache/snapshot_*.json` |
| 业务日志 | 写入 `data/shadow/report/yyyyMMdd.md`，不写 `data/report/` |
| 通知 | 只记入 `fw.db` 的 notifications 表（status=shadow），**不发送** |
| 前提/定位更新 | 只保留在决策记录里，不调用 thesis.py |
| evaluate / calibrate / core review | 跳过，仍由旧任务执行（这三项会写 rules_auto.json、core_auto.json 等线上文件） |

## 2. 安装

```bash
# 1) LLM 配置（只放在这个文件里，权限 600；不要写进项目）
cat > ~/.config/fate-wheel/env <<'EOF'
FW_LLM_BASE_URL=https://<anthropic 兼容 endpoint>
FW_LLM_MODEL=<model id>
FW_LLM_API_KEY=<key>
# 可选：额外请求头，格式 `Name: value;Name2: value2`（不要用 JSON：systemd 会剥掉双引号）
# FW_LLM_HEADERS=X-Sub-Module: claude-code-internal
# 可选：备用模型（Prefect 重试时切换）
# FW_LLM_FALLBACK_PROVIDER=openai_compat
# FW_LLM_FALLBACK_BASE_URL=...
# FW_LLM_FALLBACK_MODEL=...
# FW_LLM_FALLBACK_KEY=...
# FW_LLM_FALLBACK_HEADERS=...
EOF
chmod 600 ~/.config/fate-wheel/env

# 当前机器的实际做法：从 MiniMax Code 配置（custom_provider.mafia-anthropic）一次性复制，
# 默认 claude-opus-5-5、备用 claude-sonnet-5-5，带 X-Sub-Module 请求头。MCode 里换 Key 后需重新执行：
#   python3 cache/_copy_llm_key.py    # 只打印 Key 长度，不打印内容
# 连通性测试：.venv/bin/python cache/_llm_ping.py

# 2) 安装：环境、数据库导入与对账、Prefect server、work pool、全局并发 net=1、注册部署
bash setup/agent_system/install.sh             # 不使用 systemd（server 用 nohup 启动，worker 需手动启动）
bash setup/agent_system/install.sh --systemd   # 使用 systemd（需要 /etc/wsl.conf 里设置 [boot] systemd=true）
```

Windows 侧的保活、06:20 唤醒和看门狗沿用现有计划任务机制（第 6.6 节）。看门狗需要检查两项：`curl http://127.0.0.1:4200/api/health`，以及 `main.py ctl status` 里 worker 的心跳。

## 3. 日常

| 做什么 | 命令 |
|---|---|
| 今天跑得怎样 | `.venv/bin/python main.py ctl status` |
| 看当天决策与校验结果 | `python3 main.py ctl decisions [--date D]` |
| LLM 用量 | `python3 main.py ctl llm [--date D]` |
| 手动触发一次 | `.venv/bin/python main.py ctl run premarket [--date D] [--force] [--no-llm]`（加 `--local` 表示不经 worker，直接在当前进程运行） |
| 暂停/恢复定时 | `.venv/bin/python main.py ctl pause intraday` / `resume` |
| 单步排障 | `python3 main.py step overnight|archives|main|compute|gate|context|research|decide --date D` |
| 台账 | `python3 main.py store status|import|reconcile|export-csv|backup` |
| Prefect 界面 | http://127.0.0.1:4200 |

## 4. 调度（`src/fw/flows/deployments.py`）

| deployment | cron（Asia/Shanghai） | 截止时间 |
|---|---|---|
| premarket | 工作日 06:30（决策不早于 08:45） | 10:00 |
| premarket_watchdog | 工作日 08:40：当天没有盘前运行记录就补触发一次 | — |
| intraday | 9:30–11:30、13:00–15:00 每 15 分钟，共 17 个时点 | 计划时间后 5 分钟 |
| close | 工作日 15:05 | 次日 06:00 |
| weekly | 工作日 17:00，只在本周最后一个交易日执行 | 次日 06:00 |
| maintenance | 每天 20:00 | 当天 23:59 |

每个 deployment 同一时间只允许一个运行；新的运行到点时，如果上一个还没结束，取消新的（CANCEL_NEW）。

## 5. 切换到正式运行（P7）

1. 影子期运行 5–10 个交易日，对比 `data/shadow/report/` 与 `data/report/` 的结论，以及 `ctl decisions` 的校验结果。
2. 停用 MiniMax 定时任务（主力和兜底）以及旧的 Windows 计划任务。
3. 修改 `config/system.json`：`"mode": "live"`。改完后新系统会发通知、写 `data/report/`、调用 thesis.py，并接管 evaluate、calibrate 和 core review。
4. （可选）台账切到 SQLite：先运行 `python3 main.py store import`，再把 `ledger_source` 改为 `"sqlite"`；之后用 `store op add` 和 `store account set` 录入，CSV 改用 `store export-csv` 生成只读副本。`datasources.holdings` 的 `holdings()` 和 `account()` 已经加了钩子：`ledger_source=sqlite` 时自动改读 fw.db，旧引擎、快照和档案模块都不用改。注意：切换后如果旧的 MiniMax 任务还在运行，它们也会读 fw.db。
5. 重新注册部署：`.venv/bin/python main.py flows deploy`（部署的 tags 会从 shadow 变为 live）。

## 6. 验证脚本

- `setup/agent_system/validate_flows.sh`：在隔离的 Prefect 环境里实跑 premarket、intraday 和守卫跳过，数据写入 `cache/fw_test/`。
- `setup/agent_system/validate_prefect.sh`：验证 CANCEL_NEW 并发策略（及早期的停 worker 测试）。
- `setup/agent_system/validate_missed.sh`：`kill -9` worker 跨过若干时点再恢复，验证补跑（实测：积压时点全部补跑，见方案附录 D.2），随后调用 `validate_flows.sh`。
- 以上脚本都使用隔离的 `PREFECT_HOME=~/.fate-wheel/prefect-test`，同样监听 4200 端口：**正式 server 运行时不要执行**，需要时先 `sudo systemctl stop fw-prefect-worker fw-prefect-server`。
- 单元测试：`python3 main.py test`（包含 `src/tests/test_fw_*.py`，离线运行）。
