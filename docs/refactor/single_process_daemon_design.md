# fate-wheel 去 Prefect：单进程后台方案设计

> 版本：v0.2 · 日期：2026-11-30 · 状态：P0–P3 已实现（分支 `single-process-daemon`），P4 影子验证 / P5 切换未开始；实施记录见第 9 节
> 范围：仅替换编排/调度与后台进程形态；数据采集、计算、LLM 决策、存储、业务日志的规则不变。
> 关联：现行系统设计与 Prefect 验证记录见 `docs/refactor/agent_system_design.md`；部署约定见 `setup/README.md`；Agent 硬约定见 `AGENTS.md`。

---

## 0. 结论摘要

**建议采用 APScheduler 3.11.x（稳定版）+ FastAPI/uvicorn 单进程内嵌，而不是继续用 Prefect，也不采用 Rocketry / schedule / DBOS。**

核心形态：

- 一个 Python 守护进程 `fw-daemon.service` 同时承载：定时调度器、作业执行器（线程池，非子进程）、控制台 HTTP 服务（127.0.0.1:8765）、命令队列消费者。
- 业务作业仍是普通 Python 函数；新增一个约 200–300 行的进程内 Runner，负责依赖编排、重试、超时降级、并发闸与步骤状态落库。它替代 Prefect 的 `@flow` / `@task` / `.submit()` / `get_run_logger()` / 全局并发限制。
- 运行状态以业务库 `data/fw.db` 的 `job_runs` + 新增 `job_steps` 为真源；不再有 Prefect SQLite、server API、worker 心跳或 4200 端口。
- 调度表由代码（`src/fw/flows/schedule.py`）定义，启动时注册；暂停/恢复/手动触发写入 `fw.db` 命令表，由同一进程消费。
- 盘前 06:30 启动后等待至 08:45 的逻辑改为异步等待，不再占用线程 `time.sleep`；重启恢复由 `job_steps` + 启动补偿实现。

预期收益（需实测确认）：

| 指标 | 现状 | 目标 |
|---|---|---|
| 后台常驻进程 | Prefect server + worker + fw-web（3 个）+ 每个 flow run 的子进程 | 1 个 `fw-daemon` |
| 进程间通信 | worker ↔ server API、web ↔ Prefect API、web → 子进程 `fw ctl run` | 无 HTTP/socket 通信；CLI 经 `fw.db` 命令表 |
| 依赖规模 | Prefect 3.9.5 引入约 105 个包、venv 约 183MB（方案附录 D） | 显式依赖 APScheduler + FastAPI + uvicorn + jsonschema；预计显著缩小 |
| 状态源 | Prefect DB + `job_runs` 镜像 | 仅 `fw.db` + 文件日志 |

不做的事：不改变「系统算、模型定」；不改数据源与限速熔断；不改 `data/config/*` 人工维护约定；不引入进程池或任务队列服务。

---

## 1. 现状证据与必须保留的行为

依据代码盘点（`src/fw/flows/*.py`、`src/fw/service.py`、`src/fw/webapp.py`、`src/fw/cli.py`、`config/guards.json`）：

1. **七个定时作业**，Asia/Shanghai：`premarket` 06:30 工作日、`premarket_watchdog` 08:40 工作日、`intraday` 17 个时点（09:30–11:30、13:00–15:00）、`close` 15:05、`weekly` 17:00、`stock_selection` 周六 10:00、`maintenance` 每天 20:00。定义在 `src/fw/flows/deployments.py:18-30`。
2. **业务函数与编排已分离**。`src/fw/flows/flows.py` 只做顺序/依赖/重试/超时/降级；实际逻辑在 `fw.collectors`、`fw.compute`、`fw.agent`、`fw.jobs`。这是去掉 Prefect 成本低的关键前提。
3. **必须保留的 Prefect 语义**：
   - task 重试：`sync_ledger` 1 次/30s；采集 2 次/60s、180s；`decide` 1 次/30s 且重试时切备用模型（`flows.py:96-104` 读 `prefect.runtime.task_run.run_count`）；检索 0 次、失败降级。
   - task 超时：120s–2400s 不等；flow 超时 300s–10800s。
   - 全局联网并发 `net=1`（`flows.py:33-34` 的 `concurrency("net")`），覆盖采集与检索，不覆盖 LLM 决策。
   - 每个 deployment 同时只有一个运行，新到点冲突时取消新运行（CANCEL_NEW）。
   - 错过时点恢复后补跑，再由 `deadline_guard` 按时窗跳过过期时点（现有验证见方案附录 D.2）。
   - `on_failure` / `on_crashed`：写 `job_runs.failed` 并发「【系统】」告警，同一 run 只告警一次（`flows/common.py:291-303`）。
4. **业务真源已在项目内**：`job_runs`、`datasets`、`decisions`、`advices`、`triggers`、`llm_calls`、`notifications` 均在 `data/fw.db`；`data/daily/<日期>/` 与 `data/report/` 是数据/业务日志。Prefect 自身 DB 只是执行状态镜像。
5. **对 Prefect 运行时的隐式依赖**必须显式化：
   - `deadline_guard._scheduled_time()` 从 `prefect.runtime.flow_run` 取计划时间和 run_id（`flows/common.py:34-46`）。
   - `premarket_watchdog` 调 `prefect.deployments.run_deployment(...)` 触发盘前（`flows.py:295-309`）。
   - `maintenance` 调 Prefect API 清理 90 天前的运行记录（`flows.py:163-186`）。
   - `decide` 用 `prefect.runtime.task_run.run_count` 决定是否切备用模型。
   - `webapp.run_flow()` 用 `subprocess.run([python, main.py, "ctl", "run", ...])` 提交作业（`webapp.py:273-298`）。
6. **三进程托管**：`fw-prefect-server`、`fw-prefect-worker`、`fw-web`；`fw start` 依次重启三者。盘中重启 worker 会中断时点，需 `fw ctl reap` 与手动补跑。

---

## 2. 框架选型

### 2.1 候选对比（资料截至 2026-11-30）

| 框架 | 版本/成熟度 | 与本项目需求的匹配 | 结论 |
|---|---|---|---|
| **APScheduler 3.11.x** | 3.11.3（PyPI 2026-06-28；文档 3.11.3.post11），稳定版 | 官方支持 cron + 时区、ThreadPoolExecutor、`max_instances=1` 防重入、`coalesce` 合并错过运行、`misfire_grace_time` 迟到宽限、pause/resume、MemoryJobStore/SQLAlchemyJobStore、事件监听。**不提供 DAG 与业务级重试**，由本项目 Runner 补齐 | **采用** |
| APScheduler 4.x | 4.0.0a6（pre-release） | 4.x 重写为 Task/DataStore/EventBroker 模型，原生 async；但官方文档明确写明 4.0 是 pre-release 且可能不兼容变更，不建议生产使用 | 不采用；待 4.x 稳定后再评估 |
| Rocketry | 2.5.1，MIT，文档完整 | 条件表达式与任务流水线很强；但默认 `task_execution="process"` 会起子进程，与单进程目标冲突，需显式改为 `thread`；`main` 模式会阻塞调度器；DB 存储运行任务不是其强项（官方文档反而建议需要任务入库时选 APScheduler） | 备选，不采用 |
| schedule | 1.2.x，无外部依赖 | 进程内、极轻；但没有持久化、misfire、coalesce、并发限制、运行状态查询，需自行实现大部分机制 | 不采用 |
| DBOS Transact | Python SDK，支持 `@DBOS.scheduled`、数据库内 schedule、backfill、exactly-once | 耐久执行能力强；但要求把步骤改造成 workflow/step 并引入独立系统库，迁移成本高于「APScheduler + 已有 fw.db」；本项目已具备业务幂等与 `job_runs` | 不采用；作为未来需要跨进程崩溃续跑时的升级路径 |
| 纯 asyncio + 自写 cron | 无依赖 | 最大可控；但 misfire、时区、cron 语义、pause/resume 都要自己写并测试，收益不足以抵消维护成本 | 不采用 |

关键事实来源：

- APScheduler 用户指南（3.x）：组件划分、调度器/执行器选型、`MemoryJobStore` 与 `SQLAlchemyJobStore`、`max_instances` 默认 1、`misfire_grace_time`、`coalescing`、pause/resume、事件订阅。<https://apscheduler.readthedocs.io/en/3.x/userguide.html>
- APScheduler 4.x 用户指南与版本历史：`Scheduler`/`AsyncScheduler`、同步调度器内部跑异步事件循环、`coalesce=latest/earliest/all`、4.0 系列 pre-release 警告。<https://apscheduler.readthedocs.io/en/master/userguide.html> · <https://apscheduler.readthedocs.io/en/master/versionhistory.html>
- APScheduler PyPI 版本。<https://pypi.org/pypi/apscheduler/json>
- Rocketry 文档：cron、条件、流水线、执行模式、默认 `process`、配置选项。<https://rocketry.readthedocs.io/en/stable/> · <https://rocketry.readthedocs.io/en/stable/handbooks/task/execution.html> · <https://rocketry.readthedocs.io/en/stable/handbooks/config.html>
- Rocketry 官方对比：需要任务入库时建议 APScheduler；Rocketry 优势在自动化条件表达式。<https://rocketry.readthedocs.io/en/stable/rocketry_vs_alternatives.html>
- schedule README/FAQ：进程内调度、轻量、并行执行需另配。<https://github.com/dbader/schedule> · <https://schedule.readthedocs.io/en/stable/faq.html>
- DBOS 定时工作流文档：cron、schedule 持久化、backfill、pause/resume。<https://docs.dbos.dev/tutorials/scheduled-workflows>

### 2.2 决策理由

1. **单进程约束**：APScheduler 3.11 的 `AsyncIOScheduler` 可与 FastAPI/uvicorn 共用一个事件循环；作业放入 `ThreadPoolExecutor`（同一进程内的线程），不启用 `ProcessPoolExecutor`。
2. **语义覆盖度最高**：cron + 时区、迟到合并、防重入、暂停/恢复这几项恰好是本项目当前依赖 Prefect 的核心能力，均可用官方配置直接表达，不需要重写。
3. **迁移面可控**：Prefect 的 DAG/重试/状态镜像本来就只能算「薄编排层」；用 Runner 显式实现后，业务函数签名不变，测试仍可脱离框架。
4. **稳定版优先**：4.x 的 async 原生模型虽更契合，但官方明确不建议生产使用；升级时只需替换调度适配层，Runner 与业务函数不动。
5. **不选 Rocketry 的决定性因素**：其默认执行模式会产生子进程；即使配置成 `thread`，它没有比 APScheduler 更强的 misfire/coalesce 语义，却引入条件表达式这套新的心智模型。

---

## 3. 目标架构

### 3.1 进程与部署形态

```
WSL systemd
└─ fw-daemon.service（单个 Python 进程，Restart=always）
   ├─ asyncio 事件循环
   │  ├─ APScheduler AsyncIOScheduler（Asia/Shanghai，7 个 job）
   │  ├─ uvicorn + FastAPI（127.0.0.1:8765，workers=1，无 reload）
   │  ├─ 命令队列消费者（轮询 fw.db.job_commands）
   │  └─ Runner：依赖编排 / 重试 / 超时 / 信号量
   ├─ ThreadPoolExecutor(max_workers=4~6)：执行现有同步业务函数
   ├─ threading.Semaphore / asyncio.Semaphore：net=1、llm=1
   └─ 共享内存中的限速/熔断状态（现有 _http.py 原样复用，需审计线程安全）
```

- 删除 `fw-prefect-server.service`、`fw-prefect-worker.service`、`fw-web.service`；不再监听 4200。
- Windows 侧「WSL 保活 + 交易日唤醒 + 看门狗」保留，但看门狗改查 8765 的 `/api/health` 与 `journalctl -u fw-daemon`，不再查 Prefect API。
- 控制台仍是 `http://127.0.0.1:8765/web/console.html`，`fw view` 入口不变。
- CLI（`fw ctl ...`）不是常驻进程；它通过 `fw.db.job_commands` 提交命令，不直接调用 Prefect API、不启动业务子进程。

### 3.2 模块划分（新增 / 修改）

| 模块 | 职责 | 来源 |
|---|---|---|
| `src/fw/daemon.py` | 进程入口：建库迁移 → 注册调度 → 启动监听 → 启 uvicorn → 优雅退出 | 新增，替代 `fw.service` 的三服务编排 |
| `src/fw/flows/schedule.py` | 唯一调度表：job 名、cron、时区、默认 `RunContext` 参数 | 由 `deployments.py` 改写；`fw flows deploy` 删除 |
| `src/fw/flows/runner.py` | `RunContext` / `StepSpec` / 依赖执行 / 重试 / 超时 / 步骤落库 / 信号量 | 新增，替代 `@flow`/`@task` 装饰能力 |
| `src/fw/flows/flows.py` | 五个流程改为普通函数 `run_premarket(ctx)` …，内部调 `runner.run(specs, ctx)` | 去装饰，保留步骤顺序与降级策略 |
| `src/fw/flows/selection.py` | 同上，周六选股流程 | 去装饰 |
| `src/fw/flows/common.py` | `deadline_guard` 改为读 `RunContext`；失败告警钩子改为 Runner 回调 | 修改 |
| `src/fw/control.py` | `job_commands` 生产/消费、pause/resume、重放补偿 | 新增 |
| `src/fw/webapp.py` | 与 daemon 同进程；运行状态读 `fw.db`；触发走 `control.enqueue()` | 修改，去掉 `subprocess.run` 与 `SV.status_line()` |
| `src/fw/cli.py` | `ctl run/pause/resume/status` 改为写命令表/读库；删 `flows deploy` | 修改 |
| `src/fw/store/migrations/002_single_process.sql` | `job_steps` / `job_commands` / `job_control`，`job_runs` 增列 | 新增 |
| `setup/systemd/fw-daemon.service` | 单服务单元 | 新增；删三个旧单元 |
| `pyproject.toml` | 删 `prefect`；显式加 `apscheduler>=3.11,<4`、`fastapi`、`uvicorn[standard]` | 修改，`uv.lock` 重新生成 |

### 3.3 调度表与运行上下文

`src/fw/flows/schedule.py` 示例结构：

```python
JOBS = {
    "premarket": JobSpec(crons=["30 6 * * 1-5"], deadline="10:00", call=run_premarket),
    "premarket_watchdog": JobSpec(crons=["40 8 * * 1-5"], deadline="09:20", call=run_watchdog),
    "intraday": JobSpec(crons=INTRADAY_CRONS, deadline="slot+5m", call=run_intraday),
    "close": JobSpec(crons=["5 15 * * 1-5"], deadline="next+06:00", call=run_close),
    "weekly": JobSpec(crons=["0 17 * * 1-5"], deadline="next+06:00", call=run_weekly),
    "stock_selection": JobSpec(crons=["0 10 * * 6"], deadline="23:59", call=run_selection),
    "maintenance": JobSpec(crons=["0 20 * * *"], deadline="23:59", call=run_maintenance),
}
```

统一 APScheduler 默认：`coalesce=True`、`max_instances=1`、`misfire_grace_time` 按 `config/guards.json` 的 deadline 推导、时区 `Asia/Shanghai`。

每次运行构造不可变的 `RunContext`，代替 Prefect 的运行时对象：

```python
@dataclass(frozen=True)
class RunContext:
    job: str
    run_id: str              # 定时：fw-<job>-<计划时间紧凑串>；手动：加 -m<序号>
    scheduled_at: datetime   # 计划触发时间，不是实际开始时间
    trade_date: str | None
    slot: str | None         # intraday 的 HH:MM
    force: bool
    decide_llm: bool
    trigger: str             # cron | catchup | watchdog | manual | console
    attempt: int = 1
```

要点：

- `scheduled_at` 由 APScheduler 的 `CronTrigger.get_next_fire_time(previous, now)` 从回看窗口起点向前枚举至「最后一个不晚于 now 的触发点」得到，避免用「实际开始时间」误判盘中时点是否过期；手动运行由参数显式指定。3.x 没有 `get_previous_fire_time()`，不要调用不存在的方法。
- `deadline_guard(flow, trade_date, slot, force=False, ctx: RunContext | None)` 保留现有 5 项检查（calendar / trade_date / window / dedup / precondition），删除 `_scheduled_time()` 中 `prefect.runtime` 依赖。
- `per_slot` 去重由 `max_instances=1` + 确定性 `run_id` + `job_runs` 唯一键共同保证；`per_day` / `per_week` 仍走 `records.runs_on()`。
- `decide` 的备用模型切换改为读 `ctx.attempt`，函数签名新增 `attempt: int = 1`；不再 import `prefect.runtime.task_run`。

### 3.4 Runner：用普通代码表达编排

`StepSpec` 把现有 `@task` 参数搬进数据：

```python
@dataclass(frozen=True)
class StepSpec:
    name: str
    fn: Callable[..., Any]
    timeout_s: int
    retries: int = 0
    delays: tuple[int, ...] = ()       # 秒，如 (60, 180)
    net: bool = False                   # 受 net=1 信号量约束
    optional: bool = False              # 失败降级，不阻断下游
    depends_on: tuple[str, ...] = ()
```

执行语义：

1. `runner.run(specs, ctx)` 按 `depends_on` 拓扑排序；无依赖的步骤用 `asyncio.gather` 并发启动，替代 `.submit()` / `.result()`。
2. 同步业务函数用 `await asyncio.to_thread(fn, ...)` 执行（同一进程、线程池），不进入事件循环直接跑。
3. 重试与退避在 Runner 内实现，语义对齐现有 task；`attempt` 递增并传入 `fn`，供 `decide` 切备用模型。
4. 超时用 `asyncio.wait_for`。**注意：这是「停止等待并记账」，不能强杀已阻塞的线程**；真正的兜底仍是现有 `_http.py` 的 HTTP 超时与 LLM client timeout（见风险 R2）。
5. `optional=True` 的步骤（当前只有 `research_digest`）异常时返回 `{"ok": False, "error": ...}`，写降级标记，主流程继续。
6. 每一步的每次尝试写一行 `job_steps`；事件监听同时写 `logs/<d>/sched.log`。控制台的「运行状态」页签读 `job_steps`，不再调 Prefect API。
7. `net=True` 的步骤在进入前获取 `net` 信号量（初值 1，与现状一致）；LLM 步骤获取独立 `llm` 信号量（初值 1，避免并发调用压垮额度）。两个信号量都是进程内对象。

`premarket` 中的等待改写：

```python
async def run_premarket(ctx):
    prepare = await runner.run(PREPARE_SPECS, ctx)   # 采集/计算/门/上下文
    await sleep_until(ctx, config.decide_not_before) # asyncio.sleep，不占线程
    if ctx.decide_llm:
        return await runner.run(DECIDE_SPECS, ctx)
```

若进程在等待期间重启，`job_steps` 中已有 `prepare=completed` 但无 `decision`，启动补偿会在截止时间前重新只跑 DECIDE 阶段；无需重复采集。

### 3.5 状态、恢复与幂等

新增/调整的表：

```sql
CREATE TABLE job_steps (
  run_id TEXT NOT NULL, step TEXT NOT NULL, attempt INTEGER NOT NULL,
  status TEXT NOT NULL,                 -- running/completed/failed/skipped/timeout
  started_at TEXT, ended_at TEXT, timeout_s INTEGER,
  error TEXT, summary TEXT,
  PRIMARY KEY (run_id, step, attempt)
);

CREATE TABLE job_commands (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  job TEXT NOT NULL, action TEXT NOT NULL, payload TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'pending',  -- pending/running/done/failed
  created_at TEXT NOT NULL, started_at TEXT, finished_at TEXT, result TEXT, error TEXT
);

CREATE TABLE job_control (
  job TEXT PRIMARY KEY, paused INTEGER NOT NULL DEFAULT 0,
  updated_at TEXT NOT NULL
);

ALTER TABLE job_runs ADD COLUMN trigger TEXT;      -- cron/catchup/watchdog/manual/console
ALTER TABLE job_runs ADD COLUMN phase TEXT;        -- prepare/decide，兼容旧行为空
```

恢复设计：

- **启动时补偿**：扫描 `JOBS` 每个 cron 在过去 `lookback_hours`（默认 24）内的预期触发点；若 `job_runs` 中没有对应确定性 `run_id`，且未过守卫截止时间，则补一条 `catchup` 运行。盘中只补最近一个缺失时点，`premarket` 由 watchdog 与补偿双保险。
- **崩溃标记**：启动时把 `job_runs.status='running'` 的旧记录改为 `crashed`，释放重入槽位（替代 `fw ctl reap`）。
- **幂等**：采集按 `<日期>/<数据集>` 覆盖写并重算 sha256；决策与通知按 `(trade_date, slot)` 去重（`notifications.dedup_key` 已有 UNIQUE）；补偿重跑不重复发通知。
- **清理**：`maintenance` 删除 90 天前的 `job_runs`、`job_steps`、已完成 `job_commands`；`cleanup_prefect_runs` 步骤直接删除。

### 3.6 控制台与 CLI

- `webapp.status()`：读 `job_runs` / `job_steps` / `job_control` + 内存中的 scheduler 状态（下次触发时间、job 是否 paused、当前线程数）；不再调用 systemctl、Prefect API。
- `webapp.run_flow()`：改为 `control.enqueue(job, payload)`，写入 `job_commands` 并回传 `command_id`；守护进程在 0.5–1s 内消费。前端可轮询结果。
- `fw ctl run|pause|resume`：同样写 `job_commands`；`pause/resume` 额外写 `job_control`，daemon 调用 `scheduler.pause_job()/resume_job()`。
- `fw ctl status|decisions|llm`：只读 `fw.db`，不需要与 daemon 通信。
- `fw start|stop|view`：只操作 `fw-daemon.service`；`fw web` 前台命令改为启动同一 daemon（便于排障），不再单独运行第二套服务。
- 配置热更新：`config/guards.json`、`config/system.json` 等仍每次运行读取，改完无需重启；**改 cron 需重启 daemon**（调度表在代码里）。`mode` 切换不再需要 `fw flows deploy`。

---

## 4. 迁移计划

| 阶段 | 内容 | 验收标准 |
|---|---|---|
| P0 准备 | 新分支；`pyproject.toml` 去 Prefect、加 APScheduler/FastAPI/uvicorn；锁定依赖；冻结规则参数 | `fw test` 全绿；`uv.lock` 可复现 |
| P1 运行时骨架 | `daemon.py`、`runner.py`、`schedule.py`、`control.py`、002 迁移；`fw-daemon.service` | 单元测试：cron 触发、重试/退避、超时降级、依赖并发、net 信号量、pause/resume；进程内启停正常 |
| P2 流程去壳 | `flows.py` / `selection.py` 去掉 Prefect 装饰；`common.py` 改 `RunContext`；`decide` 改 `attempt`；watchdog/cleanup 改写 | 离线逐项对齐：步骤顺序、重试次数、降级标记、通知去重与旧系统一致 |
| P3 控制台与 CLI | web/ctl 改读 `fw.db` + 命令队列；删 4200 与三服务编排；更新 `setup/README.md` | 控制台 6 个页签与运行状态页显示正常；手动触发、暂停/恢复、盘中防重入可用 |
| P4 影子验证 | 新 daemon 与旧系统并行 5–10 个交易日，通知只写影子渠道 | 无漏跑/重复；时点偏差 ≤ 1 分钟；决策 JSON 与校验结果与旧系统可解释一致 |
| P5 切换 | 停旧三服务、启用 `fw-daemon.service`；观察 1 周；确认后删旧代码与文档中的 Prefect 描述 | `ps` 只有一个后台 Python 进程；4200 关闭；一周无漏跑、无重复通知 |

工期粗估：P0–P3 约 6–9 个工作日；P4 需 5–10 个交易日；P5 切换 1 天 + 1 周观察。

---

## 5. 风险与限制

| 编号 | 风险 | 影响 | 缓解 |
|---|---|---|---|
| R1 | 单进程故障域扩大：未捕获异常或 uvicorn 崩溃会带倒调度器 | 全部定时作业停摆 | 每个 job 顶层 `try/except` 写 `crashed` 并发系统告警；`Restart=always`；启动补偿；禁止在 job 里 `sys.exit` |
| R2 | `asyncio.wait_for` 不能终止阻塞线程 | 超时后线程仍占用，累积可能耗尽线程池 | 依赖现有 HTTP/LLM 超时；`max_workers` 有上限；`job_steps` 记 timeout；连续超时由看门狗告警；不做强杀（强杀需子进程，与设计目标冲突） |
| R3 | 现有模块的全局可变状态（限速/熔断缓存）在多线程下竞态 | 限流失效或状态错乱 | P1 审计 `fw.sources._http` 等全局对象，必要时加 `threading.Lock`；DB 连接保持每次调用新建 |
| R4 | 补偿逻辑误补导致重复通知/重复决策 | 数据污染 | 确定性 `run_id` + `job_runs` 唯一键 + 通知 `dedup_key` + 守卫 `dedup`；补偿只补最近一个时点 |
| R5 | APScheduler 4.x 未来升级 breaking change | 调度层重写 | 锁 3.11.x；调度适配层与 Runner 分离；升级前先在隔离环境跑同一套验证 |
| R6 | Web 请求中执行耗时操作阻塞事件循环 | 控制台假死 | 配置读写与 DB 聚合走 `asyncio.to_thread`；单 uvicorn worker；请求体限长 |
| R7 | 时间来源不一致（计划/实际/业务日期） | 盘中时点误判 | 统一用 `RunContext.scheduled_at`；cron 由 `get_next_fire_time` 枚举出最后一个不晚于 now 的触发点；时区固定 Asia/Shanghai |
| R8 | 回退窗口内旧系统残留进程写同一批数据 | 重复通知 | 切换时先停旧服务再启新服务；影子期旧系统照常、新系统不通知；回退按 git 版本整体恢复，不并行双写 |

---

## 6. 验收清单（切换前必须全部通过）

1. `fw test` 全绿；P1 新增测试覆盖 Runner 与补偿逻辑。
2. 故障注入：
   - 08:00 `kill -9` daemon → 08:30 重启 → 当天 `premarket` 被补偿且只跑一次；
   - 09:45 后重启越过 10:00 → 09:45 时点跳过，10:00 时点正常；
   - 手动触发正在运行的同名 job → 被 `max_instances=1` 拒绝，`job_commands` 记录明确错误；
   - `data_gate` 失败 → 下游 `build_context` / `decide` 不执行、不发建议；
   - `decide` 第 1 次失败 → 第 2 次使用备用模型，且只发一条通知。
3. 连续 5 个交易日影子运行：定时偏差 ≤ 1 分钟；无重复 run；无重复通知；`job_steps` 可解释每个失败/降级。
4. 资源核对：`ps -ef | grep python` 只有一个后台业务进程；4200 端口无监听；`data/fw.db` 无 Prefect 表依赖。
5. 文档与命令：`setup/README.md`、`AGENTS.md`、`docs/refactor/agent_system_design.md` 中的 Prefect 描述更新；`fw flows deploy` 从 `main.py` 与帮助文本移除。

---

## 7. 性能基线与预期收益（2026-11-30 实测）

实测环境：WSL Ubuntu-22.04、项目 `.venv`、Prefect 3.9.5；采样时无 flow 在运行。`PSS` 为 `/proc/<pid>/smaps_rollup` 的实际驻留份额，比 RSS 更能反映真实占用。

| 指标 | 当前实测 | 新方案目标 |
|---|---|---|
| 常驻进程总 PSS | server 216,432 KB + worker 94,175 KB + web 37,045 KB = **347,652 KB（约 340 MiB）** | 单进程，预计 **80–120 MiB**（待 P1 实测，非承诺值） |
| 仅 server + worker | 310,607 KB（约 303 MiB） | 同上 |
| 常驻进程总 RSS | 385,872 KB（约 377 MiB） | 同上 |
| `import prefect` | **1.09 s**，maxrss 78,232 KB | 不再导入 |
| `import fastapi, uvicorn` | 0.25 s，maxrss 42,856 KB | 仍导入 |
| 空 Python 解释器 | < 0.01 s，maxrss 10,296 KB | 基线 |
| `fw ctl status` | **1.15 s**，maxrss 83,228 KB（含 Prefect 导入 + API 查询） | 直接读 `fw.db`，预计 < 0.2 s |

由此可以区分两类收益：

1. **固定开销明显下降**：少两个常驻进程、少一次 Prefect 导入链、少一套 server ↔ worker 的 HTTP/JSON 与状态库写入。当前 process work pool 每次 flow run 还会新起一个 Python 进程，仅 `import prefect` 一项就是约 1.1 s；盘中 17 个时点每天约 19 s 纯导入开销可消除。
2. **业务吞吐基本不变**：瓶颈在数据源与 LLM 网络等待，且现有 `net=1` 全局并发已经把联网步骤串行化；单进程线程池不会比多进程更快，也不会更慢。潜在回归是 GIL 限制 CPU 密集计算、单进程故障域扩大、阻塞线程无法强杀，已在第 5 节列为风险。

## 8. 待确认事项

1. **线程池大小**：建议 4–6，需结合 17 个盘中时点的最坏并发实测；当前 `net=1` 意味着采集实际串行，主要并发来自计算与 LLM。
2. **补偿回看窗口**：默认 24 小时；若希望跨周末补跑周五 `weekly`，需设为 96 小时并加业务日期守卫。
3. **SQLite 持久化 JobStore**：一期用 `MemoryJobStore` + 启动补偿；若要求「进程重启后保留精确 next_run_time」，二期可切 `SQLAlchemyJobStore(url=sqlite:///data/fw.db)`，但必须给每个 job 显式 ID 并用 `replace_existing=True`，否则重启会重复注册。
4. **是否保留 `fw web` 前台模式**：建议保留为排障入口，但它就是 daemon 本体，不能与 systemd 服务同时运行（端口冲突）。
5. **回退策略**：影子期保留旧 systemd 单元文件但不加载；确认切换成功一个交易周后再删除。

---

## 9. 实施记录（2026-11-30，P0–P3）

### 9.1 落地文件

| 文件 | 内容 |
|---|---|
| `src/fw/daemon.py` | `Daemon`：线程池（默认 6）、AsyncIOScheduler、命令消费（每秒，控制台提交时立即唤醒）、启动补偿、30 秒心跳；`serve()` 内嵌 uvicorn；`fw daemon` / `fw web` 入口 |
| `src/fw/flows/runner.py` | `RunContext` / `StepSpec` / `run()`：依赖并发、重试退避、超时、可选步骤降级、net=1 / llm=1 进程内闸、`job_steps` 落库、`sleep_until` |
| `src/fw/flows/schedule.py` | 唯一调度表 `JOBS`（cron、作业超时、迟到宽限、入口）、确定性 run_id、触发点枚举、`execute()`（作业级超时 + 失败记账告警） |
| `src/fw/control.py` | `job_commands` / `job_control` 读写、启动恢复 `recover()`、心跳 |
| `src/fw/flows/flows.py`、`selection.py` | 去掉 Prefect 装饰；步骤表参数与旧 task 一一对应；流程为 `async def run_xxx(ctx)` |
| `src/fw/flows/common.py` | `deadline_guard(..., ctx)` 读 `RunContext`；`on_job_failure()` 替代 `on_flow_failure` |
| `src/fw/webapp.py` | FastAPI；去掉 `/api/restart` 与子进程提交，新增 `/api/health`、`/api/pause`、`/api/resume`、`/api/command` |
| `src/fw/service.py`、`cli.py`、`main.py` | 只管 `fw-daemon`；`ctl run/pause/resume` 写命令队列，`ctl status` 只读库；删 `flows deploy`、`ctl reap` |
| `src/fw/store/migrations/003_single_process.sql` | `job_steps` / `job_commands` / `job_control`；`job_runs` 加 `trigger`、`phase`（002 已被选股迁移占用，故为 003） |
| `setup/systemd/fw-daemon.service`、`setup/install.sh`、`setup/validate_flows.sh` | 单服务；安装时停用（不删除）旧三服务；隔离实跑改用 `--local` |
| `src/tests/test_fw_daemon.py` | Runner、调度表、命令队列、daemon、盘前只补决策、decide 切备用模型 |

### 9.2 与第 3 节设计的差异

1. **crontab 星期编号**：APScheduler 3.x 的 `CronTrigger.from_crontab` 不转换星期（它的 0=周一），直接用会把 `1-5` 当成周二到周六、选股的 `6` 变成周日。`schedule.cron_trigger()` 自己解析并把星期转成 `mon-fri` 等缩写，测试覆盖。
2. **迟到宽限**：`misfire_grace_time` 按 `config/guards.json` 截止时间推导后写在 `JobSpec.grace_s`（盘前 3.5 小时、盘中 5 分钟等）；是否真正执行仍以守卫为准。
3. **防重入**：除 APScheduler `max_instances=1` 外，daemon 自己维护「作业 → 运行中任务」表，定时与手动共用；定时撞上运行中的同名作业时丢弃并写 sched.log，手动触发在 `job_commands` 记明确错误。
4. **启动补偿**：每个作业只看回看窗口内**最后一个**计划时点；没有 `job_runs` 记录或状态为 `crashed` 才补（沿用确定性 run_id，过期由守卫记 skipped）；暂停的作业不补；同一次补偿里补了盘前就不再补盘前兜底。
5. **盘前只补决策**：准备阶段完成后 `job_runs.phase=decide`；同一 run_id 再次运行时跳过准备阶段。
6. **命令过期**：后台不在线期间提交、超过 10 分钟仍未被接手的命令在启动时作废，避免重启后突然跑一个过时的手动运行。
7. **盘前兜底**：不再调用 Prefect API，改为往命令队列放一条 `trigger=watchdog` 的盘前运行。
8. **信号处理**：uvicorn 退出后会用默认处理器重新抛出 SIGTERM，导致 `stop()` 来不及执行；daemon 改为自己接管 SIGTERM/SIGINT，停止顺序为调度器 → 取消运行中的作业（等 10 秒）→ 写「已停止」心跳。
9. **R3 线程安全审计**：`_http.py` 的限速与熔断已有锁；业务模块里没有无过期时间、会跨天变旧的进程内缓存（`engine/evaluate.py` 的 `_cache` 只在 `jobs._main` 起的子进程里使用；`util/names.py` 有 120 秒 TTL；`schema.py` 缓存静态文件）。收盘 / 周报里旧 evaluate / calibrate / core review 仍以子进程方式调用，这是业务步骤本身的实现，不属于调度层。

### 9.3 实测（隔离配置 `cache/fw_test/system.json`，端口 8799）

| 指标 | 结果 |
|---|---|
| 依赖 | `uv` 锁定后 venv 23 个包、19 MB（旧 105 个包、183 MB） |
| 常驻内存 | 启动并跑完一次 maintenance 后 **PSS 42,110 KB、RSS 54,780 KB、5 个线程**（旧三进程 PSS 合计 347,652 KB） |
| 单元测试 | `fw test` 154 个全部通过 |
| 命令队列 | `fw ctl run maintenance --force --wait` 1 秒内完成；`ctl pause weekly` 即时生效，`ctl status` 显示 `next=null` |
| 启动补偿 | 19:00 启动：盘前 06:30、盘中 15:00、维护 11-29 20:00 三个缺失时点被补，守卫均以「已过截止时间」记 skipped；暂停的 close 未补 |
| 优雅停止 | SIGTERM 后 0.1 秒内停止，日志有「已停止」，心跳 `stopped=true`，`ctl status` 显示后台不在线 |

### 9.4 未完成

- P4 影子验证、P5 切换：需要用户决定开始时间；切换方式是合并分支后在非盘中时段执行 `bash setup/install.sh --systemd`（会停用旧三服务并启动 `fw-daemon`）。
- Windows 侧看门狗不在本仓库：切换时要改为检查 `http://127.0.0.1:8765/api/health` 与 `journalctl -u fw-daemon`。
- 第 6 节故障注入中「08:00 kill -9 → 08:30 重启盘前被补且只跑一次」「decide 第 1 次失败第 2 次用备用模型且只发一条通知」需在影子期用真实数据做；对应逻辑已有单元测试。
