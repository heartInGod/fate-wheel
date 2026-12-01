# fate-wheel 重构技术方案：后台独立运行的 Agent 系统

> 版本：v0.5 · 日期：2026-11-28 · 状态：已实施（P0–P5、P7 切换完成；P5b 前端未做）
> 范围：数据获取、数据计算、日志、LLM 调用、调度、存储六部分的目标架构与迁移路径。
> v0.2：联网检索确定为 `research_digest` 作业经 `mcode exec` 完成（第 5.6 节），补充验证记录（附录 C）。
> v0.3：编排框架确定为 **Prefect 3**（自托管、SQLite），取代自写守护进程；重写第 3.3/3.4 节与第 6 节，更新日志、存储、模块映射、实施计划与风险，新增 Prefect 验证记录（附录 D）。
> v0.4：新增第 10 节「前端（看板）重构」：现有看板改由本地服务 fw-web 提供数据，新增决策、运行状态页签与录入表单。
> v0.4.1：确定组合风险预算一期**只提示、不裁剪**（不计入 `max_buy_qty`，改为 `advisory` 字段与校验标记），见第 3.1、3.2、5.5、9.2 节。
> v0.5（2026-11-28）：已切换为 live（`config/system.json` mode=live），MiniMax 定时任务与 Windows 计划任务已停用；旧代码按依赖闭包迁入 `src/fw/`（sources / engine / tools / util），旧调度（syssched、catchup、collect_snapshot、MiniMax prompts）及无引用模块已删除，`intraday_rules.md` 的规则部分并入 `docs/rules.md`，`DATA_SOURCES.md` 移到 `docs/data_sources.md`。下文的旧模块路径与迁移表保留为设计记录，实际路径以第 5.1 节末尾的「实现说明」为准。
> v0.6（2026-11-30）：**去 Prefect，改为单进程后台 `fw-daemon`**（APScheduler 3.11 + FastAPI/uvicorn + 进程内 Runner），设计与验收见 `docs/refactor/single_process_daemon_design.md`。本文中关于 Prefect server / worker、deployments、work pool、4200 界面、`fw flows deploy`、`fw ctl reap` 的描述（第 1、3.3、4、6 节，附录 D 等）均已失效，保留为历史记录；编排语义（步骤、重试、超时、net=1、守卫、开盘前兜底）不变。

### 决策摘要（截至 v0.6）

| 事项 | 结论 | 位置 |
|---|---|---|
| 决策权 | 系统只算事实、状态、上限、证据；模型是唯一决策者，只输出 Decision JSON；硬约束由校验器保证 | 第 1、3.2、5.3、5.5 节 |
| 决策调用 | 代码直接调用模型 API（Anthropic Messages / OpenAI 兼容），不再经 MiniMax Code Agent | 第 5 节 |
| 决策循环 | 模型每步只输出符合 `fw/turn` schema 的 JSON（请求数据或提交决策），不使用原生工具调用；函数由系统执行；自写循环，上限 20 步 | 第 5.2 节 |
| 联网检索 | `research_digest` 作业经 `mcode exec` 完成，结果作为带来源的证据进入上下文包；失败按数据缺失降级 | 第 5.6 节、附录 C |
| 编排与调度 | 单进程后台 `fw-daemon`：APScheduler cron 定时；进程内 Runner 表达步骤依赖、重试、超时、net=1 / llm=1 并发闸；状态写 `fw.db` 的 `job_runs` / `job_steps` | `single_process_daemon_design.md` |
| 进程托管 | WSL systemd 托管一个 `fw-daemon` 服务；Windows 任务计划程序负责保活、唤醒、看门狗（查 8765 的 `/api/health`） | 同上 3.1 节 |
| 存储 | 长文本 MD；数据 JSON + JSON Schema；台账、业务数据与运行状态全部在 SQLite（`fw.db`） | 第 2、7 节 |
| 日志 | 保留 `logroll`（90 天滚动）；新增 LLM 与检索记录；调度说明写 `logs/<d>/sched.log`，步骤明细在 `job_steps` | 第 4 节 |
| 前端 | 控制台页面由 `fw-daemon` 内的网页服务（FastAPI）提供接口实时读取；「服务运维」页签看调度、运行与步骤，手动触发、暂停 / 恢复 | 第 10 节 |

---

## 0. 背景与目标

### 0.1 现状问题（为什么要重构）

| 问题 | 表现 | 根因 |
|---|---|---|
| 决策权错位 | 规则代码直接输出「买入 700 股」，模型只负责执行与润色（11-27 巨人网络案例） | `core_value.plan_actions`、`signals_engine`、`open_trades` 输出的是动作而不是数据；prompt 又要求模型照抄 |
| 调度不可控 | 09:00 盘前任务实际 11:20 才跑；GUI 进程睡眠时静默跳过；需要主力+兜底两套 cron、catchup 补写 | 判断类任务依赖 MiniMax Code 桌面端定时任务，调度器不归项目控制 |
| 执行不可控 | 模型每次临时写脚本挖 JSON（`cache/` 下几十个 `fb_*.py`、`_parse_*.py`、`cr_1400.py`），日志重复追加、命令别名冲突（`fw` 被 PowerShell 抢占） | 模型拥有 shell 和文件写权限，靠 prompt 约束而不是代码约束 |
| 数据与计算混在任务里 | 盘前任务要先抓数（`sched ensure`）、再算信号、再判断，一步慢步步慢 | 没有「数据就绪」这个独立阶段 |
| 台账是 CSV | holdings/account/operations 手工维护，`account.csv` 停在 11-25，快照市值与总资产对不上 | 没有事务、没有历史版本、没有一致性校验 |
| 组合风控形同虚设 | `portfolio_risk` 算出可买 0 股，但 shadow 模式不生效 | 风控结果没有进入决策链路 |

### 0.2 目标

1. **系统算、模型定**：代码负责采集、计算、硬约束校验、落库、通知；LLM 只负责决策，且只能通过结构化输出表达决策。
2. **后台独立运行**：由单进程后台 `fw-daemon`（systemd 托管；v0.6 前为 Prefect 3 server + worker）承载全部定时作业与多步流程，不依赖任何 Agent 桌面产品。
3. **数据先行**：每个交易日盘前任务开始前，数据准备与计算全部完成并通过校验；LLM 读到的是一份确定的「决策上下文包」。
4. **存储分层**：长文本（公告、资料、新闻）存 Markdown；数据类存带 JSON Schema 的 JSON 文件；台账与系统数据存 SQLite。
5. **可审计**：每次 LLM 调用的输入、输出、模型、token、耗时、校验结果都可追溯；系统日志按天滚动。

### 0.3 非目标

- 不做自动下单（仍然只出建议，人工在券商执行后录入成交）。
- 不改变现有数据源选择与限速/熔断策略（`_http.py` 原样保留）。
- 不做独立的 Web 后台管理系统：前端在现有看板基础上扩展（第 10 节），只开放少量受控写入，不提供参数配置、用户管理等后台功能。

---

## 1. 总体架构

```
                         ┌──────────────────────────────────────────────┐
                         │ fw-daemon（systemd 托管，单进程，仅 127.0.0.1）│
                         │ APScheduler 调度 ─ Runner 执行 ─ 控制台网页    │
                         └──────┬───────────┬───────────┬──────────┬────┘
                                │           │           │          │
        ┌───────────────────────▼──┐ ┌──────▼───────┐ ┌─▼────────┐ ┌▼───────────┐
        │ L1 采集 collectors        │ │ L2 计算       │ │ L3 决策   │ │ L4 输出     │
        │ datasources/* 原样复用     │ │ compute/*     │ │ agent/*   │ │ notify      │
        │ → JSON(schema) / MD       │ │ 事实/状态/上限 │ │ LLM 调用  │ │ report(MD)  │
        └───────────┬──────────────┘ └──────┬───────┘ │ 校验器    │ │ dashboard   │
                    │                       │         └─┬────────┘ └─▲──────────┘
                    ▼                       ▼           │            │
        ┌──────────────────────────────────────────────▼────────────┴──────────┐
        │ 存储：data/daily/<日期>/*.json（schema）· data/archive/*.md · fw.db（SQLite）│
        └───────────────────────────────────────────────────────────────────────┘
                    日志：logs/<日期>/{ops,sched,agent}.log + events.jsonl + llm/
```

分层职责（硬边界）：

| 层 | 可以做 | 不可以做 |
|---|---|---|
| L1 采集 | 联网取数、限速熔断、写 JSON/MD、记录 errors | 任何判断；写 SQLite 台账 |
| L2 计算 | 技术位、估值分区、目标价、EV 统计、可卖数量、仓位与风险上限、触发器 | 输出「买/卖/多少股」这类动作 |
| L3 决策 | 读上下文包；每步只输出符合 `fw/turn` schema 的 JSON：向系统请求只读数据，或提交 Decision | 调用任何工具或函数（由系统执行）、写文件、执行 shell、改台账、改参数 |
| 校验器 | 用硬约束检查 Decision，拒绝或裁剪并记录原因 | 替模型做方向判断 |
| L4 输出 | 落库、写业务日志 MD、渲染并发送通知；看板通过 fw-web 实时读取（第 10 节） | — |

> 和现状最大的区别：LLM **没有** shell 和文件写权限；它的唯一产出是一份符合 schema 的 JSON。prompt 里的「不得修改 xxx」全部变成代码层面的「做不到」。

---

## 2. 数据获取能力（保留）与存储设计

### 2.1 现有采集能力清单

全部保留，代码位置不变（`src/datasources/`），统一走 `_http.py` 的限速 + 熔断 + 回退。

| 类别 | 接口 / 模块 | 数据源（主 → 回退） | 覆盖 | 时效 |
|---|---|---|---|---|
| 行情 | `realtime_quotes` | 腾讯 qt.gtimg.cn | A股/港股/ETF（含 IOPV、溢价） | 实时 |
| 行情 | `index_quotes` | 腾讯 | 沪深港美主要指数 | 实时 / 隔夜 |
| 行情 | `market_status` | 腾讯 | 开市状态、交易时段 | 实时 |
| 行情 | `kline` | 腾讯 newfqkline → 东财 push2his | 日/周/月 K，前复权，本地缓存 250 根 | 日 |
| 技术 | `tech_levels` | 基于 kline 计算 | MA5/10/20/60、20/60 日高低等 | 日 |
| 基金 | `etf_premium` | 腾讯 | ETF 实时溢价 | 实时 |
| 基金 | `etf_nav_history` | 东财基金 | 净值、申赎状态 | 日（QDII 滞后） |
| 公告 | `announcements` / `cninfo_*` / `hkex_*` / `em_*` | 巨潮 / 披露易 → 东财 | A股、港股、场内基金 | 日内 |
| 公告档案 | `sync_announcements` / `read_announcements` | 上者 → 本地 MD | 持仓 + 自选 | 增量 |
| 资金 | `fund_flow_realtime` / `fund_flow_daily` | 东财 → 新浪 | 个股/ETF 主力资金 | 实时 / 日 |
| 资金 | `margin` | 东财数据中心 | 两融（T+1） | 日 |
| 资金 | `connect_flow` | 东财 kamt | 南向资金 | 实时 |
| 资金 | `sector_flow` / `sina_sector_flow` | 东财 → 新浪 | 行业/概念板块资金榜 | 实时 |
| 新闻 | `stock_news` | 东财资讯搜索 | 个股新闻 | 实时 |
| 新闻 | `flash_news` / `policy_news` | 新浪 7x24 | 全市场快讯、政策/国家队快讯 | 实时 |
| 资料 | `profile` / `company_profile` / `main_business` / `fund_profile` | 东财 F10 / 天天基金 | 公司概况、主营构成、基金档案 | 周/月 |
| 资料档案 | `sync_profiles` / `read_profile` | 上者 → 本地 MD | 持仓 + 自选 | 每日最多一次 |
| 商品 | `commodity` | 中钨在线 / 新浪期货 / 新浪外盘 / 东财 BDI | 钨、铝铜金、油气、BDI 等 | 日 |
| 大盘 | `market_flow.collect()` | 新浪/东财/腾讯 | 涨跌家数、涨跌停、成交额及分位、主力资金、两融余额、外盘 | 日 / 实时 |
| 大盘 | `market_pulse.pulse()` / `etf_shares()` | 腾讯 5 分钟 K / 上交所 | 宽基 ETF 量比、份额净申购 | 实时 / 日 |
| 估值 | `core_value` 内部采集 | 东财数据中心 | PE/PB 及 5 年分位、一致预期 EPS、机构目标价、财报 | 周 |
| 估值 | `etf_value` 内部采集 | 中证指数 / 蛋卷 / 新浪美股 / 东财 F10 | 指数 PE 历史、ETF 规模/成交/费率 | 周 |
| 行业 | `industry_heat` 内部采集 | 东财 datacenter / clist / kline / fflow | 全市场财报汇总、行业指数、行业资金 | 周（季报日更） |
| 校准 | `calibrate` 内部采集 | 新浪 5 分钟 K / 腾讯日 K | 约 41 个交易日分钟线 | 日（增量） |
| 研究 | `research/expand.py` | 社保持仓数据 | 自选股候选 | 季 |
| 台账 | `holdings` / `account` / `operations` / `watchlist` / `thesis` | 本地 CSV/JSON | — | 人工 |

**重构动作**：接口函数不改；在其外面包一层 `collectors/`，每个 collector = 「调用若干接口 → 规范化 → 按 schema 校验 → 落盘 → 写 manifest」。台账类接口改为读 SQLite（见第 7 节）。

### 2.2 存储分类原则

| 数据性质 | 存储 | 理由 |
|---|---|---|
| 长文本、给人和 LLM 读的（公告、公司资料、新闻摘要、政策快讯、经验文档、业务日志） | **Markdown** | 可读、可 diff、可直接塞进 prompt |
| 结构化数据（行情、K 线、技术位、资金、两融、商品、大盘宽度、估值、计算结果） | **JSON + JSON Schema** | 有类型、可校验、按日归档、便于回放 |
| 台账与系统数据（持仓、账户、成交、自选、定位前提、信号与决策、评估、作业运行、LLM 调用、通知） | **SQLite** | 事务、并发、历史、查询 |
| 人维护的配置（规则参数、风险策略、调度表、LLM 配置、通知渠道） | **JSON 配置文件**（入 git） | 人工编辑、可 review |

### 2.3 目录布局

```
data/
  fw.db                              # SQLite 主库（WAL）
  daily/2026-11-27/                  # 按交易日归档的数据包（只增不改，失败重跑生成新版本）
    manifest.json                    # 本日所有数据集的状态、schema 版本、sha256、耗时、errors
    market/
      indices.json                   # 指数（含隔夜美股）
      breadth.json                   # 涨跌家数、涨跌停、成交额分位、主力资金、两融、外盘
      pulse.json                     # 宽基 ETF 量比 + 份额净申购
      sector_flow.json               # 板块资金榜（流入/流出）
      connect_flow.json
    securities/
      002558.json                    # 单标的数据包：行情、技术位、资金 5 日、两融 3 日、溢价、公告索引
      ...
    commodity.json
    news/
      flash.md                       # 上一交易日 15:00 以来 7x24
      policy.md                      # 政策/国家队快讯
      stocks/002558.md               # 个股新闻摘要
    compute/                         # L2 计算产物（见第 3 节）
      regime.json  levels.json  core_state.json  risk.json  triggers.json  ...
      context_premarket.json         # 给 LLM 的决策上下文包（结构化）
      context_premarket.md           # 同内容的压缩 Markdown（实际进 prompt）
    intraday/
      0945.json  1000.json ...       # 盘中时点快照
  archive/
    announcements/002558.md          # 公告档案（增量、只增不删）
    announcements_text/002558/2026-11-27_<id>.md   # （二期）公告正文转文本
    profiles/002558.md
  cache/                             # 纯缓存，可随时删（kline、分钟线、industry、http）
  config/                            # 原 data/config/ 不变
  experience/                        # 经验文档 MD 不变
  report/                            # 业务日志 MD 不变（日报、eval、calib、core）
  backup/                            # SQLite 每日备份，保留 30 天
schemas/                             # JSON Schema 定义（入 git）
prompts/                             # LLM prompt 模板（入 git，带版本号）
logs/                                # 系统日志（见第 4 节）
```

### 2.4 JSON 文件统一信封

所有 JSON 数据文件都用同一个外层结构，内层 `data` 由各自 schema 约束：

```json
{
  "schema": "fw/security_daily",
  "schema_version": 1,
  "trade_date": "2026-11-27",
  "as_of": "2026-11-26T15:00:00+08:00",
  "generated_at": "2026-11-27T07:41:12+08:00",
  "job_run_id": "20261127-0730-collect_main-1",
  "sources": ["tencent", "eastmoney"],
  "errors": [{"item": "margin", "error": "熔断中", "at": "07:41:03"}],
  "data": { }
}
```

约定：

- `as_of` 是数据所描述的时点，`generated_at` 是落盘时间，两者分开（解决「09:00 快照其实是 11:19 数据」这类混淆）。
- 缺失字段写 `null` 并在 `errors` 里说明；**禁止**用估计值填充（对应现在「接口不可用，未臆造」的约定，改由代码保证）。
- 金额统一「元」、比例统一「%」、市值「亿元」，在 schema 的 `description` 里写明单位。

### 2.5 主要 Schema（示意）

`schemas/security_daily.schema.json`（单标的盘前数据包）：

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "fw/security_daily/v1",
  "type": "object",
  "required": ["code", "name", "market", "quote", "tech"],
  "properties": {
    "code":   {"type": "string", "pattern": "^[0-9]{6}$|^[0-9]{4,5}\\.HK$"},
    "name":   {"type": "string"},
    "market": {"enum": ["SH", "SZ", "HK"]},
    "kind":   {"enum": ["stock", "etf", "qdii_etf", "hk_stock"]},
    "quote": {
      "type": "object",
      "required": ["price", "prev_close", "pct", "quote_time"],
      "properties": {
        "price": {"type": "number"}, "prev_close": {"type": "number"},
        "open": {"type": ["number", "null"]}, "high": {"type": ["number", "null"]}, "low": {"type": ["number", "null"]},
        "pct": {"type": "number", "description": "%"},
        "amount_wan": {"type": ["number", "null"], "description": "成交额，万元"},
        "limit_up": {"type": ["number", "null"]}, "limit_down": {"type": ["number", "null"]},
        "premium_pct": {"type": ["number", "null"]}, "iopv": {"type": ["number", "null"]},
        "quote_time": {"type": "string"}
      }
    },
    "tech": {
      "type": "object",
      "properties": {
        "ma5": {"type": ["number","null"]}, "ma10": {"type": ["number","null"]},
        "ma20": {"type": ["number","null"]}, "ma60": {"type": ["number","null"]},
        "high20": {"type": ["number","null"]}, "low20": {"type": ["number","null"]},
        "high60": {"type": ["number","null"]}, "low60": {"type": ["number","null"]},
        "atr20_pct": {"type": ["number","null"]}
      }
    },
    "fund_flow": {"type": "array", "items": {"$ref": "#/$defs/flow_day"}},
    "margin":    {"type": "array", "items": {"$ref": "#/$defs/margin_day"}},
    "announcements": {
      "type": "object",
      "properties": {
        "archive_path": {"type": "string", "description": "data/archive/announcements/<code>.md"},
        "new": {"type": "array", "items": {"$ref": "#/$defs/ann_ref"}}
      }
    }
  },
  "$defs": {
    "flow_day":   {"type": "object", "required": ["date"], "properties": {"date": {"type": "string"}, "main_net": {"type": ["number","null"]}, "main_net_pct": {"type": ["number","null"]}, "close": {"type": ["number","null"]}, "pct": {"type": ["number","null"]}, "source": {"type": "string"}}},
    "margin_day": {"type": "object", "properties": {"date": {"type": "string"}, "rzye": {"type": ["number","null"]}, "rz_net": {"type": ["number","null"]}}},
    "ann_ref":    {"type": "object", "required": ["date", "title", "url"], "properties": {"date": {"type": "string"}, "title": {"type": "string"}, "category": {"type": ["string","null"]}, "url": {"type": "string"}, "source": {"type": "string"}}}
  }
}
```

需要定义的 schema 列表（一期）：

| schema id | 文件 | 生产者 |
|---|---|---|
| `fw/manifest` | `daily/<d>/manifest.json` | 每个 collector / compute 作业 |
| `fw/indices` | `market/indices.json` | collect_overnight / collect_main |
| `fw/breadth` | `market/breadth.json` | collect_main（market_flow） |
| `fw/pulse` | `market/pulse.json` | collect_main（market_pulse） |
| `fw/sector_flow` | `market/sector_flow.json` | collect_main |
| `fw/security_daily` | `securities/<code>.json` | collect_main |
| `fw/commodity` | `commodity.json` | collect_overnight |
| `fw/intraday_snapshot` | `intraday/<HHMM>.json` | snapshot 作业 |
| `fw/regime` / `fw/levels` / `fw/core_state` / `fw/risk_state` / `fw/triggers` | `compute/*.json` | L2 计算 |
| `fw/decision_context` | `compute/context_*.json` | context 作业 |
| `fw/decision` | SQLite `decisions.payload` | L3 决策（LLM 输出） |

校验实现：新增依赖 `jsonschema`（纯 Python，约 1 个包）。若坚持零依赖，可写一个只支持 `type/required/enum/pattern/items/$ref` 子集的轻量校验器（约 150 行），二选一，**建议直接引入 jsonschema**。

### 2.6 Markdown 存储规范

| 文件 | 内容 | 写入方式 |
|---|---|---|
| `archive/announcements/<code>.md` | 公告档案表（现有格式不变） | 增量追加、按链接去重 |
| `archive/announcements_text/<code>/*.md` | （二期）重大公告正文：PDF → 文本 → 截取摘要，带原文链接 | 只对财报/重大事项类公告抓取 |
| `archive/profiles/<code>.md` | 公司资料/基金档案（现有格式不变） | 每日最多刷新一次 |
| `daily/<d>/news/flash.md`、`policy.md` | 时间 + 内容，按时间倒序 | 每次采集覆盖写当日文件 |
| `daily/<d>/news/stocks/<code>.md` | 时间、标题、媒体、摘要、链接 | 盘前采集 |

每个 MD 文件顶部带 YAML front matter（`code`、`updated_at`、`source`、`count`），方便代码读取元数据而不用解析正文。

---

## 3. 数据处理能力（保留）与盘前计算流水线

### 3.1 现有计算能力清单

| 模块 | 能力 | 重构后定位 |
|---|---|---|
| `quotes.tech_levels` | 均线、高低点、偏离度 | 保留，纯计算 |
| `datasources/ops.py` | T+1 可用数量推导 | 保留，改读 SQLite |
| `fees.py` | 手续费、保本价 | 保留 |
| `auto_params.py` | ATR 动态阈值、EV 查表、凯利定量、仓位/现金约束 | 保留计算；**去掉「EV≤0 即屏蔽」的决策语义**，只输出 EV、胜率、样本数、上限 |
| `calibrate.py` | 回放规则、校准 k 值、生成 `rules_auto.json` | 保留，收盘后运行 |
| `signals_engine.py` | 支撑/压力位、做T成对区间、规则候选、去重、二选一 | 拆成两部分：`levels`（价位与阈值，事实）+ `triggers`（规则触发的「观察」，带证据，不带动作结论）；角色不再从定位文字的关键词推断 |
| `core_value.py` | 长线估值、目标价、分区、成本约束、`plan_actions` | 保留估值与分区；`plan_actions` 改为输出 **状态 + 上限**（离目标仓位差额、成本约束触发项、最大可买数量），不输出「买入 N 股」 |
| `etf_value.py` | ETF 指数估值 | 保留 |
| `industry_heat.py` / `policy_signal.py` | 行业景气分、政策加分 | 保留，周度 |
| `market_regime.py` | 市场宽度分档 | 保留 |
| `signals_engine.classify_pulse` | 国家队迹象分级 | 保留 |
| `portfolio_risk.py` | 情景损失、风险预算、可买容量 | 保留；一期结果作为**提示**进入上下文包（`advisory.portfolio_risk`），不计入 `max_buy_qty`、不裁剪；保留参数开关，以后可改为硬约束 |
| `risk_core.py` | 长线风险状态与执行台账 | 保留，状态写 SQLite |
| `datasources/thesis.py` | 前提时效判断 | 保留，改读 SQLite |
| `evaluate.py` | 收盘评估、分组统计 | 保留；新增「系统倾向 vs 模型决策」分组 |
| `premarket_brief.py` | 把快照压成 10KB Markdown | 演进为 `context_builder`（第 5.4 节） |
| `build_dashboard.py` | 看板数据 | 保留，改读 SQLite + daily 包 |
| `catchup.py` | 补写漏跑时段 | 删除；由 Prefect 定时 + `deadline_guard` + 开盘前补触发取代（6.5 节） |
| `collect_snapshot.py` / `syssched.py` | 时点快照、锁、ensure | 删除；时点快照成为 intraday flow 的第一步，锁由 Prefect 并发限制取代 |
| `experience_store.py` | 经验文档路径与清理 | 保留 |

### 3.2 计算输出原则：只给「事实、状态、上限、证据」

以长线仓为例，`compute/core_state.json` 单标的结构从现在的

```json
{"action": "买入（补到目标仓位 10%，分批）", "qty": 700}
```

改为

```json
{
  "code": "002558",
  "zone": "buy",
  "target": 45.0, "upside_pct": 150.7,
  "cost": 19.688, "breakeven": 19.703, "pnl_pct": -8.8,
  "weight_pct": 6.9, "target_weight_pct": 10.0, "gap_to_target_yuan": 13435,
  "flags": [
    {"id": "cost_dilution_ok", "detail": "现价 17.95 ≤ 成本×0.92=18.11"},
    {"id": "trend_down", "detail": "低于 MA20，连续 3 日主力净流出"},
    {"id": "portfolio_risk_over_budget", "detail": "组合已知情景损失 20.8% > 预算 15%"}
  ],
  "limits": {"max_buy_qty": 700, "max_buy_reason": "离目标仓位差额（整手）", "max_sell_qty": 1700},
  "advisory": {"portfolio_risk": {"over_budget": true, "loss_pct": 20.8, "budget_pct": 15.0, "capacity_qty": 0}},
  "ev": {"rule": "add_rebound_support", "basis": "stock|weak", "ev_yuan": -211, "win": 0.60, "n": 135}
}
```

要点：`flags` 是证据，`limits` 是硬上限，`advisory` 是只提示不裁剪的参考上限，**没有** `action` 字段。买不买、买多少由 LLM 决定，买多少不能超过 `limits.max_buy_qty`（由校验器保证）；超出 `advisory` 时不裁剪，但模型必须说明理由（见 5.5 节）。

`max_buy_qty` 一期只由可执行性约束决定：现金、单只上限、长线/交易仓预算、离目标仓位差额。组合风险预算不计入（第 9.2 节第 4 项的决定）。

### 3.3 交易日时间线（由 Prefect 调度）

下表的「时间」是各步骤的**计划时间**。盘前各步骤都在同一个 `premarket` flow 里按依赖顺序推进：上游完成即开始下游，不靠到点触发（见 3.4 节）；只有 `decide_premarket` 设了「不早于 08:45」的等待，保证用上当天最新的隔夜数据。

| 时间 | 作业 | 内容 | 产出 |
|---|---|---|---|
| 06:30 | `collect_overnight` | 隔夜美股/外盘、商品价格、上一交易日 15:00 以来快讯与政策快讯、ETF 份额（上交所前一晚发布） | `market/indices.json`、`commodity.json`、`news/*.md`、`market/pulse.json`（份额部分） |
| 07:00 | `sync_archives` | 持仓+自选公告增量同步、资料档案刷新 | `archive/*.md`、`securities/*` 的公告索引 |
| 07:30 | `collect_main` | 日 K 增量、技术位、近 5 日资金流、两融、板块资金、南向、市场宽度/成交额/主力资金/两融余额、个股新闻 | `securities/*.json`、`market/*.json`、`news/stocks/*.md` |
| 07:45 | `research_digest` | 代码生成当日检索问题（归因、到期前提、突发事件），逐个调用 `mcode exec` 联网检索并校验来源（第 5.6 节）；失败记为检索缺失，不阻塞后续作业 | `research/*.md` |
| 08:15 | `compute_premarket` | T+1 可用、手续费、市场分档、脉搏分级、长线分区与状态、ETF 估值状态、组合风险、风险台账、前提时效、价位与阈值、EV 表、自选价位、上一交易日评估摘要 | `compute/*.json` |
| 08:35 | `data_gate` | 检查 manifest：关键数据集（行情、持仓、账户、长线状态、风险）缺失则重试至 08:50；非关键缺失打降级标记 | manifest 的 `ready=true/false` |
| 08:40 | `build_context` | 生成决策上下文包 | `compute/context_premarket.{json,md}` |
| 08:45 | `decide_premarket` | 调 LLM → 校验 → 落库 → 业务日志 → 通知（目标 09:05 前送达，早于 09:15 集合竞价） | SQLite `decisions`、`report/<d>.md`、飞书 |
| 09:30–11:30、13:00–15:00 每 15 分钟 | `snapshot` → `compute_intraday` → `decide_intraday`（仅当有触发器） | 时点快照、触发器计算；**无触发不调 LLM** | `intraday/*.json`、`compute/triggers_<HHMM>.json` |
| 15:05 | `collect_close` | 收盘行情、当日资金流、板块资金 | `intraday/1500.json` |
| 15:40 | `evaluate` | 建议评估 | `report/eval/*`、SQLite `evaluations` |
| 16:00 | `calibrate` | 动态阈值校准 | `derived/rules_auto.json`、`report/calib/*` |
| 16:20 | `review_daily`（LLM） | 读评估结果，写当日复盘、维护经验文档 | `experience/*.md`、飞书简报 |
| 周五 17:00 | `core_review` + `review_weekly`（LLM） | 长线估值复查 + 周报 | `derived/core_auto.json`、`report/core/*` |
| 每日 20:00 | `maintenance` | SQLite 备份、日志与快照滚动清理、schema 自检、磁盘占用检查 | `backup/`、`logs/` |

非交易日：只跑 `maintenance` 和（周末）可选的 `sync_archives`。交易日判断用 `market_status` + 本地交易日历（kline 日期序列，另加交易所节假日表兜底）。

### 3.4 作业依赖（DAG）与 flow 划分

```
premarket flow（工作日 06:30 启动）
  trading_day ─► collect_overnight ─┐
               ├► sync_archives ────┼─► compute_premarket ─► data_gate ─► build_context ─► decide_premarket ─► publish
               └► collect_main ─────┤                                         ▲
                                    └─► research_digest ──────────────────────┘（允许失败，不阻塞）

intraday flow（09:30–11:30、13:00–15:00 每 15 分钟）
  deadline_guard ─► snapshot ─► compute_intraday ─► [有触发器] decide_intraday ─► publish

close flow（工作日 15:05）
  collect_close ─► evaluate ─► calibrate ─► review_daily ─► publish

weekly flow（每个交易日 17:00 触发，只在本周最后一个交易日执行）
  core_review ─► review_weekly ─► publish

maintenance flow（每日 20:00）
  backup_db ─► cleanup_logs_snapshots ─► cleanup_prefect_runs ─► schema_selfcheck
```

- **同一阶段的步骤放进同一个 flow**：依赖由任务之间的数据传递表达（下游参数用了上游的返回值，Prefect 自动等待），不再靠时间猜或锁文件等待。三个采集任务并行提交，联网部分受全局并发限制（6.3 节）。
- **可缺失的步骤**（`research_digest`）用 `return_state=True` 取结果：失败时在上下文包里打降级标记，flow 继续往下走。
- **关键数据缺失**（`data_gate` 抛异常）时，下游 `build_context`、`decide_premarket` 不执行；flow 进入失败状态并发系统告警。
- **跨 flow 依赖**：`intraday` 需要当天 `premarket` 的决策结果（已发建议）。`intraday` 开始时从 `fw.db` 读取当天盘前决策：有则使用；没有（盘前失败或尚未完成）则按「无盘前口径」运行并在日志注明，不等待。
- **manifest 仍然保留**：它记录数据集本身的完整性（schema 版本、sha256、errors）；Prefect 记录步骤的执行状态。两者用途不同。

---

## 4. 日志系统（保留并扩展）

### 4.1 保留

- `src/common/logroll.py` 原样保留：`logs/YYYY-MM-DD/ops.log`、跨零点换文件、保留 90 天（`FW_LOG_KEEP_DAYS`）、`stage()` 阶段计时、`THROTTLE`/`BREAKER` 事件、未捕获异常 hook。
- 业务日志 `data/report/` 不变（日报 MD、eval、calib、core），不参与滚动。

### 4.2 新增

| 文件 | 内容 | 保留 |
|---|---|---|
| `logs/<d>/ops.log` | 技术日志（现有） | 90 天 |
| `fw.db` 的 `job_runs` / `job_steps` / `job_commands`（v0.6 起；此前为 Prefect 自己的 SQLite） | 每次运行与每个步骤每次尝试的状态、耗时、错误；命令队列 | 90 天（`maintenance` 的 `cleanup_runs` 清理更早的记录） |
| `logs/<d>/sched.log` | 业务侧调度说明：跳过原因（非交易日、错过截止时间）、降级标记 | 90 天 |
| `logs/<d>/agent.log` | LLM 调用摘要：run_id、模型、输入/输出 token、耗时、费用、校验结果 | 90 天 |
| `logs/<d>/events.jsonl` | 结构化事件流（作业开始/结束、数据集就绪、决策、通知），供看板和排障查询 | 90 天 |
| `logs/<d>/llm/<run_id>.json` | 完整的 LLM 请求与响应（含 prompt 版本、上下文包哈希） | 30 天（可配，体积较大） |

LLM 调用的元数据写入 `fw.db` 的 `llm_calls`。作业运行状态以 `fw.db` 为唯一真源：`job_runs` 记每次运行（含触发来源、盘前阶段），`job_steps` 记每步每次尝试。日志文件负责细节，SQLite 负责查询统计。

### 4.3 运维入口

```
http://127.0.0.1:8765            # fate-wheel 控制台：持仓、今日决策；「服务运维」页签看调度、运行与步骤，手动触发、暂停 / 恢复
fw ctl status                    # 只读 fw.db：今日运行与未完成步骤、下一次触发、暂停开关、后台心跳
fw ctl run <作业> [--date D] [--wait]  # 写命令队列，后台一秒内执行（--local 在当前进程直接跑）
fw ctl pause|resume <作业>        # 暂停 / 恢复某个作业的定时
fw logs [tail N]                 # 系统日志（logroll）
fw ctl llm [--date D]            # 某日 LLM 调用与费用（读 fw.db）
```

---

## 5. 直接调用 LLM（替代 MiniMax Agent）

### 5.1 模块结构

```
src/llm/
  client.py        # Provider 抽象：Anthropic Messages API / OpenAI 兼容接口；超时、重试、退避
  config.py        # 读 config/llm.json；API Key 只从环境变量读
  usage.py         # token 与费用统计，写 llm_calls
  loop.py          # 自写决策循环：模型输出 fw/turn JSON → 系统校验、执行函数或交校验器 → 观察 → 下一步（5.2.4 节）
  functions.py     # 系统函数注册表：白名单、参数 schema 校验、调用上限、执行、截断（只读）
  schemas.py       # fw/turn、fw/decision 及各函数参数的 JSON Schema 与校验
src/agent/
  context_builder.py   # 由 premarket_brief.py 演进：读 compute/* → 上下文包
  tasks/premarket.py   # 盘前决策任务
  tasks/intraday.py    # 盘中决策任务（触发式）
  tasks/review.py      # 收盘复盘、经验文档维护
  tasks/weekly.py      # 周报
  tasks/thesis.py      # 前提核实（需要联网检索时）
  validator.py         # 硬约束校验
  render.py            # Decision → 通知文本 / 业务日志 MD
prompts/
  premarket.v1.md  intraday.v1.md  review.v1.md  weekly.v1.md  thesis.v1.md  system.v1.md
```

> **实现说明（v0.5 实际结构）**：全部代码在 `src/fw/` 包内，入口 `main.py`（WSL 包装命令 `fw`）。
> `fw.sources`（数据接口）· `fw.engine`（规则引擎、估值、组合风险、evaluate、calibrate、signal_store）· `fw.collectors` / `fw.compute` / `fw.daily` / `fw.schema` ·
> `fw.llm.{config,client,functions,loop}` · `fw.agent.{context,validator,render,output,tasks,research}` · `fw.flows.{common,flows,deployments}` ·
> `fw.store.{db,ledger,records}` + `migrations/001_init.sql` · `fw.jobs` · `fw.cli` · `fw.notify` · `fw.dashboard` · `fw.tools.{record_op,thesis_cli}` · `fw.util.{logroll,datamul,experience_store}`。
> schema 定义在 `setup/gen_schemas.py`，生成到 `schemas/`。本文其余位置出现的 `src/llm/`、`src/store/`、`src/flows/`、`src/core/` 等均按此对照理解。

`config/llm.json` 示例：

```json
{
  "default": {"provider": "anthropic", "base_url": "https://<endpoint>", "model": "<model-id>",
              "api_key_env": "FW_LLM_API_KEY", "timeout_s": 180, "max_retries": 3, "max_output_tokens": 8000},
  "fallback": {"provider": "codex_sub", "codex_home": "~/.codex", "proxy_env": "FW_CODEX_PROXY", "model": null,
               "timeout_s": 240, "max_concurrency": 2},
  "failover": {"chain": ["default", "fallback"], "primary_max_retries": 1,
               "breaker": {"fails": 3, "window_s": 180, "cooldown_s": 300}},
  "tasks": {
    "premarket": {"model_ref": "default", "temperature": 0.2},
    "intraday":  {"model_ref": "default", "temperature": 0.2},
    "review":    {"model_ref": "default"}
  },
  "budget": {"daily_usd": 10, "per_call_input_tokens": 120000}
}
```

HTTP 调用沿用标准库 `urllib`（与现有 `_http.py`、`notify.py` 风格一致），不强制引入 SDK。

### 5.2 调用模式：模型只输出 JSON，函数调用由系统执行

原则：**模型的每一次输出都必须是一个符合 `fw/turn` schema 的 JSON 对象**，不使用提供方的原生工具调用（function calling / tool use）。模型只能「请求数据」或「提交决策」；请求哪些函数、参数是否合法、怎么执行、返回什么，全部由系统决定。

现在的模式是「模型拿着 shell 自己去挖数据」，慢且不可控。新模式仍然是「输出 → 观察 → 再输出」的循环，但循环、函数执行、结果截断都在项目代码里：

```
上下文包 + 函数目录 ─► 模型 ─► JSON（fw/turn）
                                │
                 系统解析 + schema 校验 ──不合格──► 错误作为观察返回（计入步数）
                                │
            ┌───── type=request ─────┐            ┌──── type=decision ────┐
            │ 白名单检查、参数校验      │            │ 校验器（5.5 节）        │
            │ 系统执行只读函数、截断    │            │ 通过/裁剪 ─► 结束、落库  │
            │ 结果作为观察返回 ─► 下一步 │            │ 拒绝 ─► 原因作为观察返回 │
            └────────────────────────┘            └───────────────────────┘
```

模型**没有**写文件、执行命令、改台账、改参数的能力，**也不在决策调用里联网**：需要联网检索的内容由盘前的 `research_digest` 作业提前完成（第 5.6 节），检索结果作为一份带来源的证据放进上下文包。

#### 5.2.1 每步输出的 Schema（`fw/turn`）

```json
{
  "$id": "fw/turn/v1",
  "oneOf": [
    {
      "type": "object", "additionalProperties": false,
      "required": ["type", "requests", "why"],
      "properties": {
        "type": {"const": "request"},
        "why":  {"type": "string", "maxLength": 300, "description": "为什么还需要这些数据"},
        "requests": {
          "type": "array", "minItems": 1, "maxItems": 5,
          "items": {
            "type": "object", "additionalProperties": false,
            "required": ["id", "fn", "args"],
            "properties": {
              "id":   {"type": "string", "pattern": "^r[0-9]{1,3}$"},
              "fn":   {"enum": ["read_announcement", "read_announcement_text", "read_profile",
                                "get_kline", "get_advice_history", "get_intraday"]},
              "args": {"type": "object"}
            }
          }
        }
      }
    },
    {
      "type": "object", "additionalProperties": false,
      "required": ["type", "decision"],
      "properties": {
        "type": {"const": "decision"},
        "decision": {"$ref": "fw/decision/v1"}
      }
    }
  ]
}
```

- `fn` 的枚举按任务生成（如盘中任务不含 `read_profile`），每个函数的 `args` 另有独立 schema，系统在执行前校验。
- 系统返回给模型的观察也是 JSON：`{"type":"observation","step":3,"results":[{"id":"r1","fn":"read_announcement","ok":true,"truncated":false,"data":…}],"remaining_steps":17}`；出错时为 `{"ok":false,"error":"…"}`。
- 系统提示词里写明：只输出一个 JSON 对象，不要代码块、不要前后说明文字、字段名用英文（来自附录 C 的实测教训）。

#### 5.2.2 结构化输出的约束方式

| 层 | 做法 |
|---|---|
| 提供方约束（能用就用） | OpenAI 兼容接口用 `response_format: {"type": "json_schema", "strict": true}`；Anthropic 接口若所选模型支持结构化输出则启用，否则靠提示词 + 预填 `{` 开头。**不传任何 tools 参数** |
| 系统校验（始终执行） | 用 `jsonschema` 校验 `fw/turn`；`type=decision` 时再校验 `fw/decision` 并交给校验器。不信任提供方的约束结果 |
| 不合格处理 | 解析失败或 schema 不符：把错误位置和原因作为观察返回，要求重新输出，计入步数；连续 3 次不合格判失败 |

这样做的好处：模型的全部输出都在一个 schema 里，可以完整校验和记录；不依赖各家 function calling 协议的差异；函数执行的入口、参数、权限只在系统代码里，模型无法越权。

#### 5.2.3 系统函数目录

| 函数 | 用途 | 实现 | 返回上限 | 单次决策调用上限 |
|---|---|---|---|---|
| `read_announcement(code, days)` | 读公告档案 | 本地 MD | 8K 字符 | 10 |
| `read_announcement_text(code, ann_id)` | （二期）读重大公告正文摘要 | 本地 MD | 8K 字符 | 6 |
| `read_profile(code)` | 读公司资料 / 基金档案 | 本地 MD | 6K 字符 | 10 |
| `get_kline(code, n)` | 补看更长 K 线（≤ 250 根） | 本地缓存 | 结构化摘要 | 15 |
| `get_advice_history(code, days)` | 该标的近 N 天的建议、校验结果与成交 | `fw.db` | 20 条 | 15 |
| `get_intraday(code, slot)` | 当日某个时点的快照 | `data/daily/<日期>/intraday/` | 单标的 | 15 |

函数全部只读，由 `src/llm/functions.py` 注册：每个函数声明参数 schema、返回截断规则和调用上限；超出上限的请求返回 `ok:false` 说明原因，不执行。

#### 5.2.4 循环实现（`src/llm/loop.py`）

```python
def run_decision_loop(task, context_md, fns, limits, client, audit):
    msgs = [system(task.prompt_version, fns.catalog()), user(context_md)]
    invalid_streak = revisions = 0
    for step in range(1, limits.max_steps + 1):                 # max_steps = 20（每次模型调用算一步）
        audit.check_budget(limits)                              # 总 token、总时长、当日费用；超出抛 BudgetExceeded
        raw = client.complete(msgs, response_schema=TURN_SCHEMA) # 不传 tools
        audit.record_step(step, raw)                            # 逐步写 logs/<d>/llm/<run_id>.json
        msgs.append(assistant(raw))
        turn, err = parse_and_validate(raw, TURN_SCHEMA)
        if err:
            invalid_streak += 1
            if invalid_streak >= 3:
                raise InvalidOutput(err)
            msgs.append(user(observation_error(step, err, limits.max_steps - step)))
            continue
        invalid_streak = 0
        if turn["type"] == "request":
            results = [fns.execute(r, task) for r in turn["requests"]]   # 白名单 + 参数校验 + 调用上限 + 截断
            msgs.append(user(observation(step, results, limits.max_steps - step)))
            continue
        result = validator.check(turn["decision"], task.limits_ctx)
        if result.accepted or revisions >= 3:
            return result                                       # 通过、裁剪；或 3 次修改后仍不合格（不合格条目丢弃）
        revisions += 1
        msgs.append(user(observation_rejected(step, result.feedback, limits.max_steps - step)))
    raise StepLimitExceeded
```

| 约定 | 说明 |
|---|---|
| 步数 | 每次模型调用算一步，上限 **20 步**（所有任务相同）；观察里告诉模型剩余步数；剩余 3 步时提示「请准备提交决策」 |
| 每步请求数 | 一步最多 5 个数据请求，系统按顺序执行，结果按 `id` 返回 |
| 时长上限 | 盘前 15 分钟（保证 09:05 前出早报）；盘中 6 分钟（不拖到下一个 15 分钟时点）；复盘、周报 20 分钟 |
| token 上限 | 单次输入 ≤ 120K；单次决策累计 ≤ 1.2M（含缓存读取）；当日费用上限见 `config/llm.json` |
| 校验器修改 | 决策被拒绝时最多修改 3 次，计入 20 步 |
| 超限处理 | 步数、时长、token 任一超限即结束，本次记为「无决策」，发系统告警（附纯数据摘要） |
| 失败处理 | 网络或 5xx 在 `client.py` 内退避重试（不计步数）；重试用尽仍是网络类错误 → `failover.py` 当场换后备模型（GPT，`codex_sub`：openai-codex SDK 复用 ChatGPT 订阅登录态），本轮循环不再切回；主模型短时连续失败则熔断、新调用直接走后备并发系统告警。步骤级重试只处理其他故障，不换模型 |
| 缓存 | 系统提示词、函数目录、上下文包放在消息前部，开启提供方前缀缓存，后续步骤只增量计费 |
| 审计 | 每步的原始输出、校验结果、请求与执行结果摘要、token、耗时写入 transcript；`llm_calls` 记录步数、请求数、格式错误次数、校验修改次数 |
| 可复现 | transcript + 上下文包 sha256 + prompt 版本 + 模型 id，可以离线重放（函数结果从 transcript 回放，不重新读取） |
| 测试 | 用录制的模型输出做离线测试：直接提交、先请求再提交、格式错误后修正、请求未授权函数、超出调用上限、校验拒绝后修改、超步数、超时 |

整个循环包在一个 Prefect task（`decide_premarket` / `decide_intraday` 等）里运行，界面上看到的是这个 task 的状态与耗时，循环细节看 transcript。

**为什么自己写**：循环逻辑约 200~300 行（含 schema 校验和观察构造）；自己写可控、好审计，函数权限、预算、transcript 格式都按项目需要定。没有选用 Pydantic AI、LangGraph、OpenAI Agents SDK 等框架（它们都以原生工具调用为核心，和「模型只输出 JSON」的约束相反）；也没有用 `mcode exec` 做决策循环（无法禁用执行命令和读写文件的工具）。

### 5.3 决策输出 Schema（`fw/decision`）

```json
{
  "task": "premarket",
  "trade_date": "2026-11-27",
  "market_view": {"summary": "……", "regime_ack": "weak", "sources": ["…"]},
  "actions": [
    {
      "code": "002558",
      "action": "buy | sell | t_pair | hold | no_add | watch",
      "sleeve": "core | trade",
      "qty": 0,
      "zone": [17.50, 17.70],
      "back_zone": null,
      "valid_until": "2026-11-27T15:00:00+08:00",
      "confidence": "low | medium | high",
      "reason": "一句话理由",
      "evidence": ["core_state.flags.trend_down", "ev.add_rebound_support=-211", "breadth.up_ratio=31.6"],
      "vs_system": "agree | override",
      "override_reason": "当系统状态倾向买入/卖出而模型不同意时必填"
    }
  ],
  "thesis_updates": [
    {"code": "605090", "premise_id": "P1", "status": "存疑", "evidence": "…", "source": "commodity:BRENT,NG"}
  ],
  "stance_updates": [
    {"code": "605090", "stance": "……", "reason": "……"}
  ],
  "notify": {"send": true, "priority": "normal"},
  "experience_refs": ["E5", "E8"]
}
```

说明：

- `evidence` 必须引用上下文包里存在的字段路径或数据，校验器会检查引用是否存在（防编造）。
- `vs_system` 让评估模块能分开统计「模型同意系统」和「模型否决系统」的胜率，替代现在的「采纳/否决」口径。
- 定位与前提的修改不再通过模型执行 `thesis.py` 命令，而是写在 `thesis_updates`/`stance_updates` 里，由代码落库（保留历史与撤回能力）。

### 5.4 上下文包（context_builder）

由 `premarket_brief.py` 演进，内容分区块，每块带来源与 `as_of`：

1. 运行信息：交易日、`as_of`、数据降级标记（哪些数据集缺失）。
2. 大盘：指数、隔夜外盘、市场宽度分档与证据、脉搏分级、政策快讯 Top N。
3. 账户与组合：总资产（标注确认日期）、现金、整体仓位、两仓市值与预算、组合风险预算占用（提示项）、可买上限。
4. 持仓逐只：行情、技术位、资金、公告（新增优先）、长线状态（第 3.2 节结构）、交易仓价位与触发、前提状态、近 5 日该标的的建议与成交历史。
5. 自选股：只展开贴近支撑/突破的。
6. 复盘：上一交易日评估摘要、分信号类型胜率、生效/观察经验条目。
7. 硬约束摘要：明确告诉模型哪些数是上限、超出会被校验器裁掉；哪些只是提示（如组合风险预算），超出不裁剪但必须说明理由。

上下文包本身落盘（`compute/context_*.json/md`），LLM 调用日志记录其 sha256，保证决策可复现。

### 5.5 校验器（validator）

LLM 输出后、落库前执行，逐条检查：

| 规则 | 处理 |
|---|---|
| 不符合 schema / JSON 解析失败 | 作为观察返回模型修改（计入 20 步，连续 3 次不合格判失败），仍失败则本次无决策，日志与通知注明 |
| 卖出数量 > 今日可卖（T+1 推导） | 裁剪到可卖数量 |
| 买入数量 > `limits.max_buy_qty`（单只上限、现金、长线/交易仓预算、目标仓位差额） | 裁剪；为 0 时整条降级为 `watch` |
| 买入时组合风险超预算（`advisory.portfolio_risk.over_budget`）或数量超过其 `capacity_qty` | **不裁剪**；该条标记 `risk_over_budget`，通知里附「组合风险超预算」提示；`reason` 未说明为何仍买入时再标记 `risk_unacknowledged`，评估中单独分组统计 |
| 数量不是整手（688 最少 200 股） | 向下取整 |
| 价格区间超出涨跌停 / 离现价过远（如 > 15%） | 拒绝该条 |
| 做T缺少反向区间、或反向区间方向不对 | 拒绝该条 |
| `evidence` 引用不存在的字段 | 标记 `unverified_evidence`，不拒绝但在日志与评估中计数 |
| 同一标的当天方向与已发信号冲突，且没有 `override_reason` | 拒绝该条 |
| 交易仓超预算时的交易仓买入 | 拒绝（做T 除外） |

每条的校验结果（通过/裁剪/拒绝+原因）写入 SQLite，通知里只发通过与裁剪后的建议。校验器只管「能不能做」，不管「该不该做」。

### 5.6 联网检索作业（research_digest，经 `mcode exec`）

方案选择：**决策调用直接走模型 API；联网检索交给 MiniMax Code CLI 的无界面模式 `mcode exec`**，作为一个受限的「检索工人」放在数据准备阶段运行。理由：

- MiniMax Code 的搜索工具不是模型自带的，而是转发到 MiniMax 服务端搜索接口（`/matrix/api/v1/mcp/web_search`），依赖账号登录；照着它的代码自己实现，拿不到搜索引擎本身，仍要另接搜索 API。
- 检索只影响「理由写得好不好」，不在决策关键路径上；失败按数据缺失处理即可，可以接受 Agent 产品的不确定性。
- 实测可行（附录 C）：中文财经来源质量好，每个问题约 40 秒。

**需要检索的问题**由代码生成，每天 1~5 个：

| 来源 | 触发条件 | 例子 |
|---|---|---|
| 大盘归因 | 上一交易日市场宽度分档为 ice/strong，或指数/板块单日涨跌超过阈值 | 「11-27 半导体、PCB、算力板块大涨的主要原因」 |
| 前提核实 | 行业/宏观/公司类前提到期，且没有可用的采集数据（商品价格类不走检索） | 「挖机 10 月销量同比」 |
| 突发事件 | 持仓相关快讯命中重大关键词，需要多来源确认 | 「英伟达暂停向东南亚交付服务器」 |

**调用方式**：

```bash
mcode exec --cwd /srv/fw-research/<日期> --permission smart \
  --timeout 5m --max-steps 12 --output-format stream-json \
  --output-schema schemas/research.schema.json \
  --system-prompt-file prompts/research.v1.md \
  --diagnostics-dir logs/<日期>/research/<问题id> "<问题>"
```

**必须由代码兜底的几点**（来自实测）：

1. **字段名写进系统提示词**：只给 `--output-schema` 时，模型会输出 Markdown 或中文字段名，导致 `STRUCTURED_OUTPUT_INVALID`；系统提示词里必须写明英文字段名、禁止代码块和前后说明文字。
2. **失败重试 1 次**：`STRUCTURED_OUTPUT_INVALID` 标记为可重试；仍失败则该问题记为「检索缺失」，写进 manifest 和上下文包的降级标记，盘前决策照常进行。
3. **来源校验**：落盘前逐条检查 `sources[].published` 是否在问题所需的时间窗内（如归因类须为当天或前一交易日），URL 是否属于白名单域名（财联社、证券时报、新华财经、同花顺、新浪财经、东方财富、交易所、政府网站等）；不合格的来源打 `stale`/`untrusted` 标记，结论只能引用合格来源。实测中出现过抓取到 2025 年旧页面的情况。
4. **工具调用审计**：解析 `stream-json` 事件，记录每次工具调用的名称与参数；出现 `web_search`/`web_fetch` 以外的工具（尤其是执行命令、读写文件）即判定本次检索无效并告警。
5. **运行隔离**：`mcode exec` 没有禁用工具的参数，仍具备执行命令的能力，「只检索」只是提示词约束。正式部署用单独的 Linux 用户（如 `fwresearch`）运行，工作目录为每日新建的空目录，使用独立数据目录（`MINIMAX_DATA_DIR`），对项目目录无读写权限；检索结果由 `research_digest` task 读取 `-o/--output-last-message` 或 stdout 后再落盘。
6. **凭证**：当前验证用的是账号登录（OAuth）。后台长期运行要确认登录态的有效期；过期时作业失败并发系统告警，由人重新 `mcode login`。若改用 API Key 方式，需要确认搜索是否仍可用（未验证）。

`schemas/research.schema.json`：

```json
{"type": "object", "required": ["question", "conclusion", "evidence", "sources"],
 "properties": {
   "question":   {"type": "string"},
   "conclusion": {"type": "string", "description": "200 字以内；查不到写「未检索到」"},
   "evidence":   {"type": "array", "items": {"type": "string"}, "description": "3~6 条，每条对应 sources 里的来源"},
   "sources":    {"type": "array", "minItems": 1, "items": {"type": "object", "required": ["title", "url"],
                  "properties": {"title": {"type": "string"}, "url": {"type": "string"}, "published": {"type": "string"}}}}
 }}
```

产出：`data/daily/<日期>/research/<问题id>.md`（front matter 带问题、检索时间、来源校验结果、token 用量），同时登记到 manifest 的 `research` 数据集。

**替换路径**：如果 MiniMax Code 的检索能力变化（版本升级改参数、登录态无法长期维持、计费不可接受），只替换这一个作业：优先换成模型提供方自带的搜索工具，其次接入中文质量好的第三方搜索 API。上下文包和决策链路不受影响。

### 5.7 现有定时任务的去向

| 原 MiniMax 任务 | 新作业 | 变化 |
|---|---|---|
| 盘前 09:00 | `premarket` flow（06:30 启动，决策 08:45） | 数据与计算提前完成；决策为 JSON 输出循环，函数由系统执行，上限 20 步（5.2 节） |
| 盘中 9:45 / 10·13·14 点每 15 分钟 / 11:00–11:30 | `decide_intraday` | 触发式：有新触发器或持仓异动才调 LLM，否则只记录 |
| 收盘 15:00 | 并入 `collect_close` + 可选 LLM 小结 | — |
| 评估 16:00 | `evaluate`（代码）+ `review_daily`（LLM） | 评估纯代码，复盘与经验维护由 LLM |
| 周五 17:00 周报 | `core_review`（代码）+ `review_weekly`（LLM） | — |
| 每日会话清理 18:00 | 删除 | 不再有会话 |
| 7 条兜底 cron、`catchup.py` | 删除 | 由 Prefect 定时 + 截止时间守卫 + 开盘前补触发兜底取代（6.5 节） |

---

## 6. 编排与调度（Prefect 3）

> **已失效（v0.6，2026-11-30）**：编排已改为单进程后台 `fw-daemon`，见 `docs/refactor/single_process_daemon_design.md`。
> 本节与附录 D 保留为历史记录；步骤、重试、超时、net=1、守卫与开盘前兜底的语义在新实现中保持一致
> （`src/fw/flows/flows.py` 的步骤表、`src/fw/flows/schedule.py` 的调度表）。

### 6.1 选型

需求：cron 定时、步骤之间有依赖（盘前分析要等数据采集完成）、每一步有可见的执行状态、失败重试、从失败处重跑；单机运行，最好能用 SQLite。

| 框架 | 结论 | 主要原因 |
|---|---|---|
| **Prefect 3** | ✅ 采用 | Python 原生（`@flow` / `@task`）；自托管 server 默认用 SQLite，单机轻量部署官方推荐；任务级状态、重试、超时、全局并发限制、cron 定时、Web 界面都有；空闲内存约 200MB |
| DBOS | 备选 | 纯库、最轻，步骤级持久化、`@DBOS.scheduled`；开源版的状态界面能力未确认 |
| Dagster | 不采用 | 生产部署要 PostgreSQL，多进程（约 600MB），以数据资产为中心的概念超出需要 |
| Temporal | 不采用 | 工作流代码有确定性限制（不能直接联网、读文件、取当前时间），改造成本高 |
| Airflow / Kestra | 不采用 | 组件重；Kestra 以 YAML 和 Java 为主 |

**框架负责**：定时触发、依赖等待、步骤状态与日志、重试与超时、并发限制、运行历史、界面、手动重跑。
**仍由项目代码负责**：交易日历、数据完整性检查（data_gate、manifest）、错过后的截止时间判断、降级标记、业务落库。

### 6.2 部署形态

```
WSL（systemd）
 ├─ fw-prefect-server.service   prefect server start --host 127.0.0.1 --port 4200
 │     存储：$PREFECT_HOME/prefect.db（SQLite）；PREFECT_HOME=~/.fate-wheel/prefect
 └─ fw-prefect-worker.service   prefect worker start --pool fw-local（process 类型）
       每个 flow run 作为子进程执行，工作目录为项目根，读取 ~/.config/fate-wheel/env（API Key 等，权限 600）
```

- **Python 环境**：项目统一用 uv 管理的 Python 3.12 venv（`.venv/`），Prefect 和业务代码在同一个环境里；`uv.lock` 锁定版本。
- **部署定义在代码里**：`src/flows/deployments.py` 声明所有 deployment（flow、cron、时区、参数、work pool），`fw flows deploy` 一次性注册或更新；改调度只改这个文件再重新注册。
- **flow 与业务代码分层**：`src/flows/*.py` 只做编排（调用顺序、重试、并发、降级），业务逻辑仍在 `collectors/`、`compute/`、`agent/` 的普通函数里，可以脱离 Prefect 单独测试。

### 6.3 flow 与 task 约定

```python
from prefect import flow, task
from prefect.concurrency.sync import concurrency

@task(retries=2, retry_delay_seconds=[60, 180], timeout_seconds=1200, tags=["collect"])
def collect_main(d: str) -> dict:
    with concurrency("net", occupy=1):          # 全局联网并发 = 1，等同现在的 fetch.lock
        return collectors.main.run(d)           # 返回数据集摘要（路径、sha256、errors），不返回大对象

@task(retries=0, timeout_seconds=600)
def research_digest(d: str) -> dict: ...

@task
def data_gate(d: str, comp: dict) -> dict:
    if comp["missing_critical"]:
        raise DataNotReady(comp["missing_critical"])   # 下游不执行，flow 失败并告警
    return comp

@flow(name="premarket", retries=0, timeout_seconds=3 * 3600)
def premarket(trade_date: str | None = None, late_ok_until: str = "10:00"):
    d = trading_day_or_skip(trade_date)                  # 非交易日：记录跳过原因后正常结束
    guard = deadline_guard("premarket", late_ok_until)   # 错过截止时间：跳过；晚于计划：打 late_tag
    a = collect_overnight.submit(d)
    b = sync_archives.submit(d)
    c = collect_main.submit(d)
    r = research_digest.submit(d, wait_for=[c])
    comp = compute_premarket(d, a.result(), b.result(), c.result())
    ctx = build_context(d, data_gate(d, comp), research=r.result(raise_on_failure=False))
    wait_until("08:45")
    dec = decide_premarket(d, ctx, late_tag=guard.late)
    publish(d, dec)
```

| 约定 | 说明 |
|---|---|
| 返回值 | task 只返回小的摘要（路径、哈希、计数、状态）；数据本身落在 `data/daily/<日期>/`，不放进 Prefect 的结果存储 |
| 幂等 | 每个 task 可重复执行：采集结果按 `<日期>/<数据集>` 覆盖写并重算 sha256；决策与通知按 `(trade_date, slot)` 去重，重跑不会重复发通知 |
| 重试 | 联网采集 2 次（间隔递增）；计算 0 次（失败即代码问题）；LLM 决策 1 次；检索 0 次（失败即降级） |
| 超时 | 每个 task 都设 `timeout_seconds`；flow 设总超时 |
| 并发 | 全局并发限制 `net`=1；每个 deployment 同时只允许一个运行（新的到点时上一个还没结束，则取消新的，记录原因） |
| 日志 | task 内用 `get_run_logger()`，同时写 `logroll`；Prefect 界面能看到每一步的日志 |
| 告警 | flow 失败、data_gate 拦截、LLM 连续失败时调用 `notify.py` 发「【系统】」消息（用 flow 的失败回调实现） |

### 6.4 调度表（deployments）

时区统一 `Asia/Shanghai`。

| deployment | cron | 说明 | 截止时间（错过后的处理见 6.5） |
|---|---|---|---|
| `premarket` | `30 6 * * 1-5` | 盘前全流程 | 10:00 |
| `intraday` | `30,45 9 * * 1-5`；`0,15,30,45 10 * * 1-5`；`0,15,30 11 * * 1-5`；`0,15,30,45 13,14 * * 1-5`；`0 15 * * 1-5` | 一个 deployment 挂多条 cron，共 17 个时点 | 计划时间后 5 分钟 |
| `close` | `5 15 * * 1-5` | 收盘采集、评估、校准、复盘 | 次日 06:00 |
| `weekly` | `0 17 * * 1-5` | 每天触发，只在本周最后一个交易日执行（节假日前的周四等） | 次日 06:00 |
| `maintenance` | `0 20 * * *` | 备份、清理、自检 | 当天 23:59 |

### 6.5 错过与补跑

Prefect 的行为：server 会提前生成未来的定时运行；到点时如果 worker 不在线（机器睡眠、WSL 被关），运行进入 `Late` 状态；worker 恢复后会领取这些运行。具体行为以附录 D 的验证为准。

> 实测（附录 D #7）：用 `flow.serve()` 方式时，进程不在线期间的时点会被**直接丢弃**，不会补跑；work pool + worker 方式的行为待补测。因此另加一条与框架无关的兜底：开盘前检查当天 `premarket` 是否有运行记录，没有就主动触发一次。

项目在每个 flow 的第一步加 `deadline_guard`，统一处理「晚了还要不要跑」：

| 情况 | 处理 |
|---|---|
| 在计划时间附近开始 | 正常执行 |
| 晚于计划但在截止时间前 | 执行，打 `late_tag`；盘前决策用最新数据重算，通知标题加「延迟」 |
| 超过截止时间 | 不执行，flow 以「跳过」结束并写明原因；盘中时点直接等下一档 |
| 同一个 deployment 积压了多个 Late 运行 | 只执行最新的一个，其余取消（盘中不会补跑过去的时点） |

补跑只基于当时真实存在的数据；过期数据不出通知（沿用现有原则，改由代码保证）。原来的 `catchup.py` 和 7 条兜底 cron 不再需要。

### 6.6 进程托管（WSL 环境）

1. **WSL 内**：启用 systemd（`/etc/wsl.conf` 里 `[boot] systemd=true`），注册 `fw-prefect-server.service` 和 `fw-prefect-worker.service`（`Restart=always`、`RestartSec=10`；worker 依赖 server）。
2. **保持 WSL 存活**：Windows 任务计划程序保留一个「登录时启动」任务，隐藏运行 `wsl.exe -d <发行版> -e sh -c "sleep infinity"`，防止空闲关机；另加一个工作日 06:20 的 `WakeToRun` 唤醒任务。
3. **看门狗**：Windows 侧每 10 分钟检查两件事：server 健康接口（`/api/health`）和 work pool 里 worker 的最近心跳；任一异常就 `wsl.exe -e systemctl restart <对应服务>`，并发系统告警。
4. **睡眠恢复**：机器唤醒后 worker 会领取 Late 运行，由 `deadline_guard` 决定执行还是跳过。

> 需验证：WSL 启用 systemd 后的空闲关机行为、`.wslconfig` 的 `vmIdleTimeout` 设置。若长期驻留不稳定，备选是在 Windows 原生 Python 上运行 Prefect server 与 worker（Prefect 支持 Windows），由 Windows 服务托管。

### 6.7 通知

`notify.py` 保留（飞书 lark-cli / 微信桥接）。新增：

- 通知记录写 SQLite `notifications`，失败不重试刷屏（沿用现规则），在下一次通知或日报里补充说明。
- 系统告警（flow 失败、数据门拦截、LLM 连续失败、看门狗发现服务异常）走同一渠道，标题区分「【系统】」与「【持仓早报】」。
- 只发正文、不发附件（沿用现规则）。

---

## 7. SQLite 存储设计

### 7.1 选型与约定

- 文件：`data/fw.db`；`PRAGMA journal_mode=WAL; foreign_keys=ON; busy_timeout=5000`。
- 访问：标准库 `sqlite3`，统一经 `src/store/db.py`（连接管理、迁移、DAO）。不引入 ORM。
- 迁移：`src/store/migrations/NNN_*.sql`，表 `schema_migrations` 记录版本，每个 flow 启动时和 fw-web 启动时自动检查并执行。
- 写入方：Prefect flow 里的作业 + fw-web 的四类写接口 + `fw` 命令行（录成交、改自选等）；WAL 保证读写并发。
- 金额 `REAL`（元），日期 `TEXT`（ISO 8601），数量 `INTEGER`。

### 7.2 表结构（一期）

```sql
-- 标的主数据
CREATE TABLE securities (
  code TEXT PRIMARY KEY, name TEXT NOT NULL, market TEXT NOT NULL,      -- SH/SZ/HK
  kind TEXT NOT NULL,                                                   -- stock/etf/qdii_etf/hk_stock
  currency TEXT NOT NULL DEFAULT 'CNY', lot INTEGER NOT NULL DEFAULT 100,
  t_plus INTEGER NOT NULL DEFAULT 1, updated_at TEXT NOT NULL
);

-- 成交流水（唯一的持仓变化依据，只增；更正用冲销记录）
CREATE TABLE operations (
  id INTEGER PRIMARY KEY, trade_date TEXT NOT NULL, trade_time TEXT,
  side TEXT NOT NULL CHECK (side IN ('buy','sell')), code TEXT NOT NULL REFERENCES securities(code),
  qty INTEGER NOT NULL CHECK (qty > 0), price REAL NOT NULL, fee REAL,
  decision_id TEXT REFERENCES decisions(id),   -- 对应哪条建议（可空）
  note TEXT, source TEXT NOT NULL DEFAULT 'manual', created_at TEXT NOT NULL
);

-- 持仓（券商对账快照；可用数量由 base + operations 推导）
CREATE TABLE holdings (
  code TEXT PRIMARY KEY REFERENCES securities(code),
  shares INTEGER NOT NULL, available_base INTEGER NOT NULL, base_date TEXT NOT NULL,
  cost REAL NOT NULL, sleeve TEXT CHECK (sleeve IN ('core','trade')),
  updated_at TEXT NOT NULL, updated_by TEXT NOT NULL
);
CREATE TABLE holdings_history (id INTEGER PRIMARY KEY, code TEXT, snapshot_json TEXT, changed_at TEXT, changed_by TEXT, reason TEXT);

-- 账户快照
CREATE TABLE account_snapshots (
  as_of_date TEXT PRIMARY KEY, total_assets REAL, market_value REAL, cash REAL,
  float_pnl REAL, position_ratio REAL, source TEXT NOT NULL,           -- broker/manual/derived
  confirmed INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL
);

-- 自选股
CREATE TABLE watchlist (
  code TEXT PRIMARY KEY, name TEXT, industry TEXT, added_date TEXT, source TEXT,
  focus TEXT, active INTEGER NOT NULL DEFAULT 1
);

-- 定位（有版本，可撤回）
CREATE TABLE stances (
  id INTEGER PRIMARY KEY, code TEXT NOT NULL, stance TEXT NOT NULL, reason TEXT,
  decided_by TEXT NOT NULL, decision_id TEXT, valid_from TEXT NOT NULL, valid_to TEXT,
  reverted INTEGER NOT NULL DEFAULT 0
);
-- 定位前提与核实历史
CREATE TABLE premises (
  code TEXT NOT NULL, pid TEXT NOT NULL, text TEXT NOT NULL,
  kind TEXT NOT NULL, supports TEXT, query TEXT, status TEXT NOT NULL,
  since TEXT, checked TEXT, evidence TEXT, source TEXT, archived INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (code, pid)
);
CREATE TABLE premise_checks (id INTEGER PRIMARY KEY, code TEXT, pid TEXT, old_status TEXT, new_status TEXT, evidence TEXT, source TEXT, checked_at TEXT, by TEXT);
CREATE TABLE commodity_links (code TEXT, series_id TEXT, PRIMARY KEY (code, series_id));

-- 决策（LLM 输出，一次调用一行）与拆分后的建议
CREATE TABLE decisions (
  id TEXT PRIMARY KEY, task TEXT NOT NULL, trade_date TEXT NOT NULL, slot TEXT,
  run_id TEXT NOT NULL, llm_call_id TEXT REFERENCES llm_calls(id),
  context_sha256 TEXT NOT NULL, prompt_version TEXT NOT NULL,
  payload TEXT NOT NULL,                       -- 完整 Decision JSON
  status TEXT NOT NULL,                        -- ok/invalid/partial
  created_at TEXT NOT NULL
);
CREATE TABLE advices (
  id TEXT PRIMARY KEY, decision_id TEXT NOT NULL REFERENCES decisions(id),
  code TEXT NOT NULL, action TEXT NOT NULL, sleeve TEXT, qty INTEGER,
  zone_lo REAL, zone_hi REAL, back_lo REAL, back_hi REAL, valid_until TEXT,
  vs_system TEXT, reason TEXT, evidence TEXT,
  validation TEXT NOT NULL,                    -- pass/clipped/rejected
  validation_note TEXT, qty_before_clip INTEGER,
  sent INTEGER NOT NULL DEFAULT 0, filled_qty INTEGER NOT NULL DEFAULT 0
);
-- 系统规则触发（原「规则候选」，作为证据保留）
CREATE TABLE triggers (
  id TEXT PRIMARY KEY, trade_date TEXT, slot TEXT, code TEXT, rule TEXT,
  direction TEXT, price REAL, detail TEXT, ev_json TEXT, created_at TEXT
);
-- 收盘评估
CREATE TABLE evaluations (
  advice_id TEXT PRIMARY KEY REFERENCES advices(id), eval_date TEXT,
  touched INTEGER, fill_price REAL, close_edge REAL, excess REAL,
  t1 REAL, t3 REAL, t5 REAL, result TEXT, detail TEXT
);

-- 系统运行数据
-- Prefect flow run 的业务镜像（步骤级状态以 Prefect 为准，这里只存关联与摘要）
CREATE TABLE job_runs (
  run_id TEXT PRIMARY KEY,                         -- Prefect flow_run_id
  flow TEXT NOT NULL, deployment TEXT, trade_date TEXT, scheduled_at TEXT,
  started_at TEXT, ended_at TEXT, status TEXT NOT NULL,   -- completed/failed/skipped/late/crashed
  late_tag INTEGER NOT NULL DEFAULT 0, degraded TEXT,     -- 降级标记（缺失的数据集）
  summary TEXT
);
CREATE TABLE datasets (
  trade_date TEXT, name TEXT, path TEXT, schema_id TEXT, schema_version INTEGER,
  as_of TEXT, generated_at TEXT, sha256 TEXT, status TEXT, error_count INTEGER, run_id TEXT,
  PRIMARY KEY (trade_date, name)
);
CREATE TABLE llm_calls (
  id TEXT PRIMARY KEY, run_id TEXT, task TEXT, provider TEXT, model TEXT,
  input_tokens INTEGER, output_tokens INTEGER, cost_usd REAL, latency_ms INTEGER,
  tool_calls INTEGER, status TEXT, error TEXT, transcript_path TEXT, created_at TEXT
);
CREATE TABLE notifications (
  id INTEGER PRIMARY KEY, channel TEXT, kind TEXT,          -- advice/system/review
  decision_id TEXT, body_sha256 TEXT, status TEXT, error TEXT, sent_at TEXT
);
```

### 7.3 留在文件里的数据

| 数据 | 位置 | 原因 |
|---|---|---|
| 规则参数、风险策略、政策事件库、调度表、LLM 配置、通知配置 | `data/config/*.json`、`config/*.json` | 人维护，需要 git diff 与 review |
| 校准产物、长线复查产物 | `data/derived/*.json` | 由代码生成，加 schema |
| 每日数据包、计算产物、上下文包 | `data/daily/<d>/` | 体积大、按日归档、便于回放 |
| 公告、资料、新闻、经验文档、业务日志 | MD | 长文本 |

### 7.4 迁移与兼容

1. 一次性导入脚本 `fw store import`：`holdings.csv`、`account.csv`、`operations.csv`、`watchlist.csv`、`thesis.json`（含 history、proposal、commodities）、`data/report/signals/*.jsonl`（导入为历史 advices/triggers）、`eval/*.json`。
2. 导入后做一致性校验：按 operations 重放出的持仓与 holdings 对账，差异列出给人确认。
3. 兼容期提供 `fw store export-csv`，生成与原格式一致的 CSV（只读备份/外部查看）。
4. 每日 20:00 用 `sqlite3` 在线备份 API 备份到 `data/backup/fw-YYYYMMDD.db`，保留 30 天。
5. 人工维护入口：`fw op add 买入 002558 700 17.60`、`fw holdings set …`、`fw account set …`、`fw watch add …`。所有写入记录操作人与时间。

---

## 8. 模块映射（旧 → 新）

| 旧 | 新 | 动作 |
|---|---|---|
| `src/datasources/*` | 不变 | 台账读取改为 SQLite |
| `src/datasources/snapshot.py` | `src/collectors/{overnight,main,intraday,close}.py` | 拆分；输出按 schema 落盘 |
| `src/core/signals_engine.py` | `src/compute/levels.py` + `src/compute/triggers.py` | 拆分；去掉动作语义与关键词分配角色 |
| `src/core/core_value.py` | `src/compute/core_state.py`（status）+ `core_review` 作业（review） | `plan_actions` 改输出状态与上限 |
| `src/core/auto_params.py` | 不变 | 去掉屏蔽语义，保留计算 |
| `src/core/portfolio_risk.py` | 不变 | 结果进入 `advisory`（一期只提示），参数开关保留，以后可改为进入 limits |
| `src/engine/record_signal.py` / `signal_store.py` | `src/store/advices.py` | jsonl → SQLite |
| `src/engine/evaluate.py` | 不变（读写改 SQLite） | 新增 vs_system 分组 |
| `src/agent/premarket_brief.py` | `src/agent/context_builder.py` | 演进 |
| `src/agent/syssched.py`、`collect_snapshot.py`、`catchup.py` | `src/flows/*`（Prefect flow 与 task） | 删除自写调度、锁与补跑；时点快照成为 intraday flow 的第一步 |
| `src/agent/notify.py` | 不变 | 增加落库与系统告警 |
| `src/agent/build_dashboard.py` | `src/web/api/*.py`（fw-web 接口） | 聚合逻辑拆成按需查询的接口；保留 `fw web export` 导出离线快照 |
| `dashboard.html`、`web/app.js`、`web/style.css` | 原位保留；`app.js` 按页签拆成 `web/pages/*.js`（ES 模块，无构建） | 数据加载从 `<script src>` 改为 `fetch` 接口；新增决策、运行状态页签与表单 |
| `setup/minimax/*`、`setup/crons.json`、`setup/scheduler/jobs.json` | `src/flows/deployments.py`（cron、参数、截止时间） | 删除旧定义；Windows 计划任务只保留保活、唤醒、看门狗 |
| `setup/minimax/prompts/*.txt` | `prompts/*.vN.md` | 重写为决策框架（不再写执行步骤和 shell 命令） |
| `intraday_rules.md` | 拆成 `prompts/`（决策原则）+ `data/config/rules_params.json`（数值）+ 校验器（硬约束） | 需人工确认拆分结果 |

---

## 9. 实施计划

### 9.1 分阶段

| 阶段 | 内容 | 验收标准 | 预估 |
|---|---|---|---|
| P0 准备 | 冻结现有规则参数；新建分支；用 uv 建项目 venv 并统一到 Python 3.12（pyproject 要求 ≥3.11；WSL 系统自带 3.10.12 且没有 pip）；锁定依赖（`uv.lock`）；清理 `cache/` 里的临时脚本 | 现有 `fw test` 全绿 | 1 天 |
| P1 存储 | SQLite schema + 迁移 + DAO；导入脚本；台账读取切换；CSV 导出 | 导入后对账无差异；看板读 SQLite 正常 | 3 天 |
| P2 采集 | collectors 拆分；JSON Schema 与信封；manifest；MD 规范 | 连续 3 个交易日 06:30–08:15 数据包完整、校验通过 | 4 天 |
| P3 计算 | levels/triggers/core_state/risk 改为状态+上限输出；compute_premarket；data_gate | 与旧引擎的价位、分区、EV 数值逐项对齐（差异可解释） | 4 天 |
| P4 决策 | LLM client、context_builder、decision schema、validator、render、prompts v1；`research_digest` 作业（问题生成、`mcode exec` 调用、来源校验、工具审计、独立用户部署） | 离线回放 10 个历史交易日：schema 合规率 100%，校验器拦截项与人工判断一致；检索作业连续 5 个交易日成功率 ≥ 90%，无非检索工具调用 | 6 天 |
| P5 编排 | Prefect server/worker 的 systemd 单元、work pool、全局并发限制；五个 flow 与 deployments；截止时间守卫；`fw ctl`；Windows 保活、唤醒、看门狗 | 模拟睡眠、重启、任务失败、上游缺数据场景全部按策略处理；界面上能看到每一步状态 | 3 天 |
| P5b 前端 | fw-web 服务与 systemd 单元；先提供与现有 `dashboard.json` 同结构的接口，再按页签拆细；新增今日决策、运行状态页签、录入成交与账户表单 | 6 个原页签显示与现在一致；新页签能看到当天决策、校验结果和每个 flow 的步骤状态；录入成交后可用数量正确 | 4 天 |
| P6 影子运行 | 新系统全流程运行，但通知只发到「影子」渠道或只写日志；旧 MiniMax 任务照常运行 | 连续 5–10 个交易日：新系统按时出决策，与旧系统并排比较 | 1–2 周 |
| P7 切换 | 停用 MiniMax 定时任务（主力 + 兜底）与旧 Windows 计划任务；正式通知切到新系统 | 切换后一周无漏跑、无重复通知 | 1 天 + 观察 |

### 9.2 待确认事项（需要张小凡决定）

1. **LLM 提供方与模型**：当前 MiniMax 任务用的是 `custom_provider:mafia-anthropic/claude-opus-5-5`，直接调用需要该 provider 的 endpoint 与 API Key；是否另配备用模型。
2. **联网检索**：已确定由 `research_digest` 作业经 `mcode exec` 完成（第 5.6 节，验证见附录 C）。仍需确认：
   - 用哪个账号长期登录、登录态多久需要重新登录；检索的计费方式与每日预算（实测每个问题约 10 万 token，其中约一半命中缓存）；
   - 是否接受用单独的 Linux 用户运行检索作业（推荐）；
   - 自定义模型（当前 `mafia-anthropic/claude-opus-5-5`）下搜索是否可用尚未测试；检索作业可以固定用 MiniMax 默认模型，不依赖这一点。
3. **盘中 LLM 频率**：建议改为「有触发器才调用」；如果希望每 15 分钟固定出一段日志，可以由代码生成无触发时的模板段落，不调 LLM。
4. ~~组合风险预算是否设为硬约束~~ **已决定（11-27）**：一期只提示、不裁剪。超预算的买入照常输出，但打 `risk_over_budget` 标记并在通知中提示；影子运行期按该标记分组评估，再决定是否改为硬约束。
5. **运行主机**：是否接受笔记本长期不睡眠/定时唤醒；若不能保证，是否考虑迁到常开的小主机或云主机（数据源都是公开接口，迁移成本低）。
6. **成交录入方式**：一期仍用命令行 `fw op add`；是否需要二期支持在飞书里回复成交（需要飞书机器人接收消息，工作量另计）。
7. **依赖策略**：已确定引入 Prefect 3（含 FastAPI、SQLAlchemy 等数十个间接依赖）和 `jsonschema`，放弃「只用标准库」的约定。依赖用 uv 锁定版本，升级前先跑附录 D 的验证脚本。
8. **Prefect 界面访问**：默认只监听 `127.0.0.1`，不设密码；如果需要在手机或其他电脑上看，需要另加反向代理和认证（`PREFECT_SERVER_API_AUTH_STRING` 只是一个共享密码）。
9. **前端写操作范围**：方案只开放录入成交、录入账户快照、撤回定位、手动触发 flow 四类；是否还需要在页面上修改规则参数或自选名单（目前建议不开放，仍改配置文件）。

### 9.3 风险

| 风险 | 影响 | 缓解 |
|---|---|---|
| 公开数据接口改版/封 IP | 数据包不完整 | 保留现有回退与熔断；data_gate 降级标记；系统告警 |
| LLM 调用失败或超时 | 盘前无决策 | 重试 + 调用级切换 GPT 兜底（熔断时告警）；仍失败时发「系统」通知并附纯数据摘要（不含建议） |
| LLM 费用失控 | 成本 | 每日预算上限、单次输入 token 上限、盘中触发式调用 |
| 检索作业失效（CLI 升级改参数、登录过期、服务端搜索不可用） | 当天没有归因与检索类前提核实 | 按数据缺失降级，盘前决策照常；系统告警；CLI 版本锁定，升级前先跑验证脚本；保留替换为其他搜索方案的路径 |
| 检索作业越权（Agent 执行命令、读写文件） | 数据或台账被改 | 独立 Linux 用户 + 空工作目录 + 独立数据目录；工具调用审计，出现非检索工具即作废并告警 |
| WSL 生命周期不稳定 | Prefect server/worker 被杀，定时运行变成 Late | systemd 自动重启 + Windows 保活任务 + 看门狗 + 截止时间守卫（6.5 节） |
| Prefect 自身问题（升级不兼容、SQLite 运行库膨胀、worker 掉线但 server 正常） | 定时运行积压或界面变慢 | 锁定版本；`maintenance` 清理 90 天前的运行记录；看门狗同时检查 server 健康接口和 work pool 里 worker 的心跳；保留 `fw ctl run` 手动触发 |
| 框架锁定 | 以后想换编排工具 | 业务逻辑放在普通函数里，flow/task 只是薄薄一层装饰；换框架只改 `src/flows/` |
| 迁移期间台账不一致 | 建议数量错误 | 导入后对账；影子运行期间新旧并行；切换前冻结 CSV 写入 |
| 新 prompt 决策质量下降 | 建议变差 | 影子期按 vs_system 分组评估；prompt 版本化，可回退 |

---

## 10. 前端（看板）重构

### 10.1 现状

| 项 | 现状 |
|---|---|
| 入口 | 根目录 `dashboard.html`（38 行骨架）+ `web/app.js`（597 行，原生 JS，无构建）+ `web/style.css`（130 行）；双击以 `file://` 打开，无需服务 |
| 数据 | `build_dashboard.py`（518 行）把快照、持仓、日志、公告、长线复查等聚合成一个 `data/derived/dashboard.js`（`window.FW_DASHBOARD_DATA`），每次任务结束后重新生成 |
| 页签 | 持仓总览、个股详情、自选股、长线 & 政策、分析日志、操作日志 |
| 实时性 | 浏览器直接用 JSONP 拉腾讯行情，每 30 秒刷新价格；其他数据只在重新生成后才更新 |
| 问题 | 数据是一次性打包，看不到「正在跑的流程」；分析日志靠解析 MD 文本；没有决策、校验、运行状态、数据完整性的视图；台账只能手改 CSV |

### 10.2 目标

1. **一个入口看全部**：持仓与行情、今天的决策与依据、系统运行状态都在 fate-wheel 自己的前端里看，Prefect 界面只作为排障的二级入口。
2. **数据实时读取**：前端通过本地接口读 `fw.db`、`data/daily/<日期>/` 和 Prefect API，不再依赖预先打包的 `dashboard.js`。
3. **保留现有页面和交互**：6 个页签、K 线、实时行情刷新全部保留，迁移以「换数据来源」为主，不重写界面。
4. **只读为主，少量受控写入**：只开放录入成交、更新账户快照、撤回定位、手动触发 flow 这几类写操作，全部走后端校验并留记录；不提供任何交易下单。

### 10.3 架构

```
浏览器 ──► fw-web（本机 127.0.0.1:8765，systemd 托管）
             ├─ 静态资源：dashboard.html、web/*.js、web/style.css
             ├─ /api/*：读 fw.db、data/daily/、data/archive/*.md、data/report/*.md
             └─ /api/runs/*：服务端转调 Prefect API（127.0.0.1:4200），浏览器不直接访问 Prefect
浏览器 ──► 腾讯行情 JSONP（保持现状，每 30 秒）
```

- **技术选型**：后端用 FastAPI + uvicorn。这两个是 Prefect 本来就带的依赖，不新增包。前端保持原生 JS，**不引入构建工具**：把 `app.js` 按页签拆成 ES 模块（`web/pages/*.js`），用原生 `fetch` 调接口。理由是现有 600 行规模用框架收益小，而无构建方案最容易长期维护。
- **`build_dashboard.py` 的去向**：里面的聚合逻辑拆成接口函数（`src/web/api/*.py`），按需查询；不再定时生成 `dashboard.js`。保留一个 `fw web export` 命令，需要时导出一份离线快照（等同现在的 `dashboard.js`），用于没起服务时双击查看。
- **访问范围**：默认只监听 `127.0.0.1`。以后要在手机上看，只需要给 fw-web 一个服务加反向代理和登录（Prefect 不对外暴露），比两个服务都开放更安全。

### 10.4 页面规划

| 页签 | 现有/新增 | 内容 | 数据来源 |
|---|---|---|---|
| 持仓总览 | 现有，改数据源 | 账户、仓位、持仓列表、指数、大盘脉搏、板块资金；新增「账户数据确认日期」和「组合风险预算占用」 | `fw.db`（holdings、account_snapshots）、`daily/<d>/market/*`、`compute/risk.json` |
| 个股详情 | 现有，改数据源 | K 线、技术位、资金流、公告、资料；新增「长线状态卡」（分区、目标价、成本约束、上限、证据 flags）与该股近期建议和成交 | `daily/<d>/securities/<code>.json`、`compute/core_state.json`、`archive/*.md`、`fw.db`（advices、operations） |
| 自选股 | 现有，改数据源 | 不变 | `daily/<d>/` 自选部分 |
| 长线 & 政策 | 现有，改数据源 | 不变 | `derived/core_auto.json`、政策报告 MD |
| **今日决策** | 新增（替代「分析日志」的主要用途） | 每次决策一张卡：建议列表（方向、数量、区间、有效期）、**系统倾向 vs 模型决策**（同意/否决及理由）、引用的证据、校验结果（通过/裁剪/拒绝及原因）、是否已发通知；可展开查看当时的上下文包和检索结果 | `fw.db`（decisions、advices）、`compute/context_*.md`、`research/*.md` |
| 分析日志 | 现有，保留 | 业务日志 MD 原文按天浏览（兼容历史） | `data/report/*.md` |
| **运行状态** | 新增 | 今天每个 flow 的步骤时间线（每一步的状态、耗时、重试次数、失败原因）、下一次触发时间、worker 是否在线；数据完整性（各数据集就绪、缺失、降级）；LLM 与检索调用次数、token、费用；按钮：手动运行某个 flow、在 Prefect 界面打开详情 | Prefect API、`daily/<d>/manifest.json`、`fw.db`（llm_calls、job_runs） |
| 操作日志 | 现有，增强 | 成交列表；新增**录入成交表单**（替代手改 CSV，写入后自动重算可用数量），以及账户快照更新 | `fw.db`（operations、account_snapshots） |
| **复盘** | 新增（可二期） | 评估结果按信号类型、系统同意/否决分组的胜率；经验文档 | `fw.db`（evaluations）、`data/experience/*.md` |

### 10.5 接口（一期）

| 方法与路径 | 用途 |
|---|---|
| `GET /api/overview?date=` | 账户、持仓、指数、脉搏、板块资金、风险预算 |
| `GET /api/stock/{code}?date=` | 单标的数据包、长线状态、公告、资料、近期建议与成交 |
| `GET /api/watch?date=` | 自选股 |
| `GET /api/core` | 长线复查结果与政策报告 |
| `GET /api/decisions?date=` / `GET /api/decisions/{id}` | 决策列表与详情（含校验结果、上下文包链接） |
| `GET /api/logs?date=` | 业务日志 MD |
| `GET /api/runs?date=` / `GET /api/runs/{flow_run_id}` | 今日 flow 与步骤状态（转调 Prefect） |
| `GET /api/datasets?date=` | manifest：数据集完整性与降级 |
| `GET /api/llm?date=` | LLM 与检索调用统计 |
| `POST /api/operations` | 录入成交（校验代码、数量、价格、日期；写 `fw.db`；返回重算后的持仓和可用数量） |
| `POST /api/account` | 录入券商账户快照（标记为已确认） |
| `POST /api/stances/{code}/revert` | 撤回模型调整的定位（等同 `thesis revert`） |
| `POST /api/runs/{flow}` | 手动触发 flow（需二次确认；盘中只允许触发 intraday） |

写接口统一：只接受本机请求、请求体用 JSON Schema 校验、每次写入记录操作人与时间、失败返回明确原因；不提供修改规则参数、删除记录、下单之类的接口。

### 10.6 迁移步骤

1. 先起 fw-web，只提供静态资源和一个 `/api/dashboard` 接口，返回与现在 `dashboard.json` **完全相同的结构**（由 `build_dashboard.py` 的函数直接生成）；前端只把数据加载方式从 `<script src>` 改成 `fetch`。确认 6 个页签显示无差异。
2. 按页签逐个改成细粒度接口（总览 → 个股 → 其他），每改一个对比一次显示结果。
3. 新增「今日决策」「运行状态」页签（依赖 P1 存储与 P4 决策落库）。
4. 新增录入成交和账户快照表单，切换后停用手改 CSV。
5. 删除定时生成 `dashboard.js` 的步骤，只保留 `fw web export`。

---

## 附录 A：LLM 任务清单与输入输出

| 任务 | 触发 | 输入（上下文包） | 输出 | 预计输入 token |
|---|---|---|---|---|
| premarket | 交易日 08:45 | 大盘、账户组合、持仓逐只、自选摘要、复盘、硬约束 | `fw/decision` | 20–35K |
| intraday | 有触发器的时点 | 当前时点快照摘要、触发器、当日已发建议、硬约束 | `fw/decision`（通常 0–3 条） | 6–12K |
| review_daily | 交易日 16:20 | 评估结果、当日决策与成交、经验文档 | 复盘 MD + 经验条目修改（结构化） | 15–25K |
| review_weekly | 周五 17:30 | 长线复查结果、一周决策与评估 | 周报 MD + 定位调整建议 | 15–25K |
| thesis_check | 前提过期或相关新闻出现 | 前提、关联商品数据、相关新闻、`research_digest` 的检索结果（模型本身不联网） | `thesis_updates` | 5–10K |
| research_digest（`mcode exec`） | 交易日 07:45，每天 1~5 个问题 | 代码生成的检索问题 | `research/*.md`（结论、证据、来源） | 实测约 10 万/问题（含 Agent 自带开销，约一半命中缓存） |

## 附录 B：与「系统算、模型定」原则的对照

| 原则 | 落实位置 |
|---|---|
| 系统只输出事实、状态、上限、证据 | 第 3.2 节；compute 产物 schema 里没有 action 字段 |
| 模型是唯一决策者 | 第 5.3 节 Decision schema；定位/前提修改也经由 Decision |
| 硬约束由代码保证，不靠 prompt | 第 5.5 节校验器 |
| 模型不同意系统时必须说明 | `vs_system` + `override_reason`，评估分组统计 |
| 决策可追溯、可复现 | 上下文包落盘 + sha256 + prompt 版本 + LLM 完整记录 |
| 联网检索不进入决策调用 | 第 5.6 节：检索结果作为带来源的证据进入上下文包，检索 Agent 无决策权 |

## 附录 C：`mcode exec` 检索能力验证记录（2026-11-27）

**环境**：WSL2 Ubuntu 22.04；MiniMax Code CLI 0.8.0（官方安装器，用户目录安装，自带 Node）；账号登录（OAuth，`minimaxModelSource=token_plan`）；默认模型 `minimax/MiniMax-M3.1-Flash`（thinking）；工作目录为隔离的空目录 `/tmp/fw_research_test`；`--permission smart`。

**文档与代码层面的结论**（[Headless 与 CI](https://agent.minimaxi.com/docs/cli/automation.md)、[配置与模型](https://agent.minimaxi.com/docs/cli/configuration.md)、`mcode exec --help`、安装包代码）：

- `mcode exec` 有 `--output-schema`、`--timeout`、`--max-steps`、`--output-format stream-json`、`--diagnostics-dir`、`--system-prompt-file`/`--append-system-prompt-file`。
- **没有禁用工具的参数**；权限只能选 smart / full / off。
- 搜索工具在运行方式为 `electron`/`tui`/`cli` 时启用，请求转发到 MiniMax 服务端 `/matrix/api/v1/mcp/web_search`，需要账号认证信息。

**实测**：问题均为「2026年11月27日A股半导体、PCB、算力板块大涨的主要原因」。

| 轮次 | 配置 | 结果 | 工具调用 | 耗时 | token（含缓存读取） |
|---|---|---|---|---|---|
| ① | 默认系统提示词 + `--output-schema` | ❌ `STRUCTURED_OUTPUT_INVALID`（输出 Markdown） | 7× web_search、1× web_fetch | 42 秒 | 151,085（缓存 69,376） |
| ② | 替换为「只检索」系统提示词 | ❌ `STRUCTURED_OUTPUT_INVALID`（中文字段名 + 代码块） | 3× web_search、1× web_fetch | 42 秒 | 108,623（缓存 54,543） |
| ③ | 系统提示词写明英文字段名、禁止代码块 | ✅ 成功；8 条来源（财联社、新华财经、同花顺、腾讯/财联社、新浪财经、中国基金报、21 财经），均带日期 | 3× web_search、1× web_fetch | 36 秒 | 104,512 |

**观察**：

- 三轮都只调用了 `web_search` 和 `web_fetch`，没有执行命令、没有读写文件；验证后检查项目目录（排除 `cache/`、`logs/`）无新修改文件。这是模型行为，不是硬限制。
- 第 ③ 轮 `web_fetch` 抓取了 `gov.cn/.../202511/...` 的页面（疑似 2025 年旧页面），说明需要来源日期校验。
- 第 ① 轮的错误被标记为 `retryable: true`。

**未验证**：自定义模型（`mafia-anthropic/claude-opus-5-5`）下搜索是否可用；API Key 方式下搜索是否可用；OAuth 登录态的有效期；连续多日运行的成功率；在独立 Linux 用户下运行的权限隔离效果。

**验证残留**：WSL 用户目录 `~/.minimax-code/`（CLI 安装，`~/.zshrc` 已加 PATH）、`/tmp/fw_research_test`、`/tmp/fw_research_out`、项目 `cache/_mcode_*`、`cache/_inspect*.sh`。


## 附录 D：Prefect 3 验证记录（2026-11-27）

> 历史记录：v0.6 起已不再使用 Prefect，单进程后台的验证见 `single_process_daemon_design.md` 第 6、7 节。

**环境**：WSL2 Ubuntu 22.04；独立目录 `~/prefect-poc`（与项目隔离）；uv 0.13.9，已配置国内镜像（`~/.config/uv/uv.toml`：Python 解释器走 npmmirror，Python 包走清华 PyPI 镜像）。首次安装没配镜像，下载 Python 3.12 超时失败；配镜像后 Python 3.12.16 用 25 秒、Prefect 用 35 秒装完。

**版本**：Prefect 3.9.5（2026-11-24 构建），Python 3.12.16，存储 SQLite 3.53.1；105 个包，venv 183MB。

**验证脚本**：`cache/prefect_poc/flow_poc.py`（模拟盘前流水线：3 个采集任务 → 计算 → 数据门 → 上下文 → 决策）、`query_states.py`（通过 API 查询状态）、`run_validation.sh`（整套验证）。server 用 `prefect server start --host 127.0.0.1`，全局并发限制用 `prefect gcl create net --limit 1`。

| # | 验证项 | 结果 | 证据 |
|---|---|---|---|
| 1 | 并行与依赖 | ✅ | 三个采集任务都在 22:50:20 开始；计算任务 22:50:28 开始，晚于三者中最后结束的一个（22:50:28） |
| 2 | 任务重试 | ✅ | 公告同步前两次抛异常，Prefect 自动重试，第三次成功，`run_count=3`，最终 Completed；flow 整体 Completed |
| 3 | 全局并发限制 | ✅ | 三段联网依次执行、没有重叠：main 22:50:22–24 → overnight 22:50:25–27 → archives 22:50:27.9–28.9。代价是采集串行，总耗时约 8 秒 |
| 4 | 数据门阻断 | ✅ | data_gate 抛异常后状态为 Failed，下游 build_context、decide_premarket 没有生成任务运行；flow 为 Failed，异常信息完整 |
| 5 | cron 定时 | ✅ | 按每分钟一次的 cron 在 22:51、22:52、22:53 准时启动，每次约 9–10 秒完成 |
| 6 | 状态查询 | ✅ | 通过 API 可读每个 flow 的计划时间、开始/结束时间、状态、参数，以及每个任务的状态、尝试次数、起止时间 |
| 7 | 错过补跑 | ⚠️ 与预期不同 | 见下文 |
| 8 | 资源占用 | ✅ | server 常驻内存约 251MB；7 次 flow 运行后 `prefect.db` 约 3MB，`PREFECT_HOME` 共 7.4MB |

**#7 错过补跑的实际行为**（本次用的是 `flow.serve()` 方式）：

- 22:53 后停掉执行进程，约 22:55:20 重新启动。
- 22:54、22:55 两个时点**没有任何运行记录**：既没有 Late，也没有补跑，被静默丢弃了。
- 重启后从下一个时点（22:56）正常继续。
- 22:57 那次刚启动就因为测试脚本结束、进程被杀，状态是 Cancelled。

**结论与对方案的影响**：

1. `serve()` 方式下，进程不在线时错过的时点会被直接丢掉。这对盘中时点正好符合「晚了就跳过」，但**对盘前不可接受**（机器睡眠醒来后盘前应当补跑）。
2. 方案第 6.2 节采用的是 **work pool + worker** 方式（server 提前生成运行记录，worker 掉线时运行应变为 Late，恢复后领取），这种方式的错过行为**还没验证**。正式开发 P5 前需要补测：停掉 worker 跨过时点，看是否出现 Late、恢复后是否被领取、积压多个时会怎样。
3. 无论哪种方式，都保留第 6.5 节的兜底：每个 flow 第一步是 `deadline_guard`；另外 `maintenance` 或看门狗在开盘前检查「今天的 premarket 有没有运行记录」，没有就手动触发一次（`fw ctl run premarket`）。这样不依赖框架的补跑行为。

**仍未验证**：work pool + worker 方式下的 Late 行为；deployment 级并发限制（新运行到点时上一个还没结束）；systemd 托管与 WSL 空闲关机；多日连续运行稳定性；Windows 看门狗。

**验证残留**：`~/prefect-poc/`（venv、`home/prefect.db`、日志）、`~/.config/uv/uv.toml`（镜像配置）、uv 缓存的 Python 3.11/3.12、项目 `cache/prefect_poc/`、`cache/_prefect_install.sh`。

> 上面「仍未验证」中的 worker 方式 Late 行为与 deployment 级并发限制，已在 D.2 补测。

### D.2 P5 补测：work pool + worker 方式（2026-11-27/28）

**环境**：项目 `.venv`（Python 3.12.16、Prefect 3.9.5），`PREFECT_HOME=~/.fate-wheel/prefect-test`，work pool `fw-local`（process 类型），gcl `net`=1。脚本：`setup/agent_system/validate_prefect.sh`、`validate_missed.sh`、`validate_flows.sh`；测试 flow `cache/prefect_poc/worker_poc.py`（tick 每分钟一次、slow 用于并发测试）。

| # | 验证项 | 结果 | 证据 |
|---|---|---|---|
| 9 | deployment 并发（`concurrency_limit=1` + `CANCEL_NEW`） | ✅ | 上一个 slow 未结束时新运行到点，被直接取消，状态信息为 “Deployment concurrency limit reached” |
| 10 | worker 掉线后的补跑 | ✅ 会补跑，且**积压全部执行** | 15:36:00 `kill -9` worker，15:39:49 重启。15:37、15:38、15:39 三个时点在 15:39:51–57 依次执行并 Completed；15:40 在 15:39:59 提前约 1 秒被领取（worker 预取）；15:35、15:36、15:41 准点执行 |
| 11 | entrypoint 方式加载业务 flow | ✅（修复后） | 首次三个业务 flow 均 CRASHED：`No module named 'fw'`；在 `src/fw/flows/flows.py` 顶部把 `src/` 加入 `sys.path` 后正常 |

**结论**：

1. work pool + worker 方式与 `serve()` 相反：掉线期间的时点不会丢，恢复后**一次性全部补跑**。盘前因此能自动补跑；但盘中时点也会全部补跑，所以必须靠每个 flow 第一步的 `deadline_guard` 过滤——盘中超过计划时点 `intraday_grace_min`（默认 5 分钟）即跳过、记为 skipped，盘前过 10:00 跳过。
2. `premarket_watchdog`（08:40）仍保留：覆盖 server 本身不在线、未提前生成运行记录的情况。
3. 积压运行与 `CANCEL_NEW` 叠加（前一个积压运行未结束时后一个被取消）的行为本次未单独测；盘中积压本应跳过，不影响结论。

**仍未验证**：systemd 托管与 WSL 空闲关机；多日连续运行稳定性；Windows 看门狗；Anthropic 接口真实调用；`research_digest` 真实调用 `mcode exec`。
