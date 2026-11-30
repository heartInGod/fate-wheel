# 周度选股与两仓体系重构方案（v0.7）

> 范围：**只考虑新架构**（`src/fw/` 的 Prefect flows + DailyPack + `validator.check()` + SQLite 留痕）。不涉及旧 CLI、旧定时链路与旧规则引擎的改造。
> **两仓定义（v0.6 确立）**：取消原短线仓（盘中触发器驱动的短打仓），按新逻辑重建——
> - **长线仓**：选股预期 **6–12 个月兑现**，不设 3 个月兑现期。
> - **短线仓**：**3 个月内兑现**，一旦兑现**分批卖出**。
> - **资金占比**：长线仓 : 短线仓 = **1 : 1**（原 80% : 20%）。
> 江化微、华胜天成都归入短线仓（两者都在约 1 个月内实现 35%–64% 涨幅，符合 3 个月兑现窗口）。
>
> **v0.7 修订**：v0.6 的 verdict 只有 `entry_zone`，隐含**单次买入**。本版补上完整的**执行计划状态机**——按信号变化分批建仓、做 T 降成本、分批兑现，每批都有触发条件、状态与额度校验，由 LLM 逐步决定动作，系统只提供计划状态与执行层硬约束。
> 本轮**只改设计文档，不改动任何代码或配置**。

## 0. 需求与事实核验

### 0.1 需求

1. 移除当前 57 只人工维护的观察股，维持 **20 只**周度重选的观察股。
2. 每周按本周表现重选：换手率、涨幅、大盘资金变化。
3. **取消原短线仓**（盘中触发器 + 做 T 价差覆盖手续费的短打逻辑），按新逻辑重建：
   - 短线仓：**3 个月内兑现，兑现即分批卖出**；
   - 长线仓：**6–12 个月兑现预期**，无 3 个月兑现期；
   - 两仓资金 **1:1**。
4. **执行不是单次买入**：按信号变化分批建仓、做 T 降成本、分批兑现，每批动作由 LLM 根据当前信号与计划状态决定。
5. 选股在周六执行，守卫按任务类型分别校验。

### 0.2 事实核验（基于代码与真实 K 线）

| 事项 | 核验结果 |
|---|---|
| 江化微 603078 | 10-30 收 21.33 → 11-27 收 28.85（**+35.3%**，约 28 天）；PE TTM 118.66×、Q3 净利 -32%、换手 17.5%；超跌反弹波段。9-01 的 34.1 → 10-30 的 21.33 跌 37.4%，高位追入是反面样本 |
| 华胜天成 600410 | 10-30 收 10.92 → 11-25 收 17.92（**+64.1%**，约 26 天）；11-27 收 20.90（+91.4%）；PE TTM 为负、PB 5.67、换手 24.9%；题材/预期驱动 |
| 两标的共同点 | 都在约 1 个月内达 35%+ 涨幅，符合「3 个月内兑现」的短线窗口；都无基本面估值锚，需位置过滤 + 风格集中度控制 |
| 当前两仓配置 | `data/config/rules_params.json`：`sleeves.core.budget_frac=0.8`、`sleeves.trade.budget_frac=0.2`（禁改文件） |
| 当前持仓分布 | `data/portfolio/holdings.csv`：11 只 = 7 只长线 + 4 只交易（禁改文件） |
| 账户规模 | 11-25 快照：总资产 439,503、现金 150,148、仓位 62%；1:1 意味着两仓各约 **219,752 元** |
| 新架构全市场接口 | 不存在：`sources/quotes.py`、`sources/capital.py` 只能按代码拉数据；必须新增候选池接口 |
| `deadline_guard` 现状 | `flows/common.py:68-97`：force 全绕过；intraday 单算时点；其余查 `DEADLINE_DEFAULT`；非 maintenance 一律查交易日；`weekly` 的「本周最后交易日」判断在 `flows.py:286` |
| `watch_tech()` 缓存 | 对缺失代码自动补拉，新观察股无需清缓存 |

### 0.3 案例与两仓定义的对齐

- **江化微、华胜天成 → 短线仓**：两者都在约一个月内兑现 35%–64%，完全落在「3 个月内兑现」窗口内。标准操作是低位介入、达标分批卖出、跌破 MA20 或资金转向提前退出。9 月高位追入江化微亏损 37.4% 说明**位置过滤是入场前提**。
- **长线仓**：不再用这两个高波动、无估值锚的标的做案例；长线仓服务于「6–12 个月有兑现预期」的标的（有持续驱动、可给出 6–12 个月目标区间）。现有 7 只持仓的「目标价前不减仓」措辞与新两仓定义不一致，需人工或授权后更新定位文本。

## 1. 新两仓体系定义

| 维度 | 长线仓 core | 短线仓 trade（新） |
|---|---|---|
| 资金占比 | **50%** | **50%** |
| 兑现周期 | **6–12 个月** | **3 个月内** |
| 入场信号 | 持续驱动（行业景气、业绩、政策、订单）+ 6–12 个月目标区间 | 超跌/放量/资金转向/板块启动 + 位置过滤 |
| 退出条件 | 达到 6–12 个月目标区间 → **分批卖出**；基本面恶化提前退出 | 3 个月内达标 → **分批卖出**；动量失效或到期未达标 → 退出 |
| 复查频率 | 每周估值 + 目标区间进度 | 每周兑现进度 + 盘中动量信号 |
| 做 T | 允许，降成本，不改变 50/50 额度与持有周期 | 允许，增厚收益，仍受 3 个月兑现窗口约束 |
| 建仓方式 | 分批建仓 3–4 批（按估值分区/信号） | 分批建仓 2–3 批（按位置/放量/资金） |
| 原逻辑处理 | 保留估值分区，去掉「目标价前不减仓」的无限期措辞 | **取消**旧的触发器驱动短打逻辑（做 T 改由执行计划管理） |

**取消旧短线仓的含义**：不再用 `engine/signals_engine.py` 的盘中触发器作为「是否交易」的依据；触发器降级为**信号属性**传给 LLM（v0.2 已确立），由 LLM 判断采纳与否。新短线仓的交易由「3 个月内兑现」目标驱动，而非触发器驱动；**做 T 不是取消，而是纳入第 6 节的执行计划状态机**，两仓都可用。

## 2. 总体设计

```
新增 flow: stock_selection（周六 10:00；守卫按本任务类型校验）
  ├─ 1. build_universe      全市场扫描 → 候选池 → 数据可得性过滤（不做选股决策）
  ├─ 2. compute_signals     批量取 60 日 K / 资金 / 换手 / 板块 → 选股信号卡
  ├─ 3. compress            信息压缩 unchanged / brief / full（三档都保留在模型视野）
  ├─ 4. analyze_candidates  逐批调 LLM，每只产出 selection_verdict（含 sleeve 与兑现周期）
  ├─ 5. aggregate           按 1:1 资金比例分别聚合长线/短线各一组候选
  └─ 6. write_watchlist     整体替换 fw.db watchlist 表 + 写 history/<日期>.json
```

`stock_selection` 只更新观察池，不产生交易动作。买入动作由盘前/盘中 flow 的 LLM 决策产生，按 verdict 的 `sleeve` 写 `core` 或 `trade`，并校验两仓资金 1:1 的额度。

## 3. 选股信号（可注册、可扩展）

沿用 v0.2 的 `signals/registry.json`，新增选股专用 lens：

| lens | 内容 | 依赖接口 | 用途 |
|---|---|---|---|
| `select.weekly_return` | 本周涨幅、近 4 周涨幅、距阶段高点位置 | `kline_batch` | 动量 + **位置过滤** |
| `select.weekly_turnover` | 本周日均换手、换手放大倍数（vs 20 日均）、量比 | `kline_batch` + `all_a_shares` | 放量确认 |
| `select.fund_flow` | 本周主力净额、融资余额变化、北向/ETF 份额 | `fund_flow_batch` / `margin_batch` / `connect_flow` | 资金转向确认 |
| `select.sector` | 所属行业本周涨幅与资金排名 | `sector_flow` / `industry_heat`（已有） | 板块 β |
| `select.volatility` | ATR、近 20 日振幅、最大回撤 | `kline_batch` | 波段可行性 |
| `select.valuation` | PE/PB、市值、行业分位 | `all_a_shares` + 财务缓存 | 风险标记（江化微 PE 118× 需标 `risk_flags`） |
| `select.event` | 本周公告、政策、新闻关键词 | `announcements_batch` / `flash_news`（已有） | 事件驱动 |
| `select.horizon_fit` | 是否有 6–12 个月持续驱动（行业景气、业绩、政策、订单） | `profile_batch` + `announcements_batch` + `policy_news` | **区分 core / trade 的核心信号** |
| `select.expected_return` | 按 sleeve 给出兑现预期：core 6–12 个月区间、trade 3 个月内幅度 | `kline_batch` + `select.sector` | 兑现目标输入 |

用户后续加新信号 = 新增 registry 条目 + analyzer 提示词 + schema 枚举值，**不改循环代码**（与 v0.2 一致）。

### 3.1 信号卡结构（选股专用）

```json
{
  "id": "select.600410.20261128",
  "code": "600410",
  "name": "华胜天成",
  "as_of": "2026-11-28",
  "weekly_return_pct": 18.2,
  "position_pct_from_high": -36.4,
  "turnover_ratio_vs_ma20": 7.8,
  "fund_turn": true,
  "sector_rank": 3,
  "sleeve_suggestion": "trade",
  "horizon_months": 3,
  "expected_return_pct": 35,
  "evidences": ["select.weekly_return", "select.weekly_turnover", "select.fund_flow"],
  "compression": "full"
}
```

## 4. 需要新增的接口（v0.4 已补全，保持不变）

所有新增数据源函数必须注册进 `src/fw/sources/__init__.py` 的 `INTERFACES`，以复用 `_http.py` 的同域限速 + 连续 3 次失败熔断 10 分钟机制，并沿用 `DataSourceError` 错误契约。

### 4.1 数据源接口

| 接口 | 建议落点 | 输入 / 输出 | 实现要点 |
|---|---|---|---|
| `all_a_shares(include_etf=False)` | **新增** `sources/universe.py` | 无 → `[{code,name,market,industry,price,pct,turnover_rate,amount,float_mv,total_mv,pe_ttm,pb,listing_date,secid}]` | 东财 push2 `clist/get`，`fs=m:0+t:6,m:0+t:80,m:1+t:2,m:1+t:23`，`pz=6000`；走 `http_json` 复用限速熔断；失败读 `cache/universe/<date>.json` 快照并标 `stale=true` + 告警，**不用旧 watchlist 静默顶替** |
| `screen_base(rows, rules)` | `sources/universe.py` | 候选行 + `signals/universe.json` → `{candidates, rejected[{code,reason}]}` | 数据可得性过滤（ST、上市 <60 日、市值 <30 亿、成交额 <5000 万、近 20 日涨幅 >50%）；**只控制候选规模，不判断哪只值得买** |
| `by_industry(name)` / `by_concept(name)` | `sources/universe.py` | 板块名 → 成分股列表 | 复用 push2 clist 板块过滤，供用户自定义行业/概念池 |
| `kline_batch(codes, count=60, adjust="qfq")` | **新增** `sources/batch.py` | → `{code: rows}` + `errors` | 并发 ≤4，复用 `quotes.cached_kline()` / `_save_kline()`；单只失败只记 `errors` |
| `fund_flow_batch(codes, days=10)` | `sources/batch.py` | → `{code: rows}` | 东财 clist 批量字段先取当日主力净额，`push2his` 逐只兜底历史 10 日 |
| `margin_batch(codes, days=5)` | `sources/batch.py` | → `{code: rows}` | 东财 datacenter 按交易日批量拉两融明细后按代码索引 |
| `announcements_batch(codes, days=7)` | `sources/batch.py` | → `{code: [新增公告]}` | 包装现有 `archive.sync_announcements(codes=...)` + `read_announcements()` |
| `profile_batch(codes)` | `sources/batch.py` | → `{code: status}` | 包装现有 `archive.sync_profiles(codes=...)` |
| `index_window(days=40)` | `sources/batch.py` | 无 → 指数日 K + 成交额 + 涨跌家数序列 | 现有 `market_flow.turnover()` 只有「当日 + 250 日分位」，缺窗口序列 |
| `write_watchlist(rows, history_dir)` | **新增** `store/watchlist.py` | 20 行 + 历史目录 | 原子写（tmp + `os.replace`）、备份 `.bak`、落 `data/watchlist/history/<日期>.json`；不改 `sources/watchlist.py` 只读语义 |

可复用（**不新增**）：`realtime_quotes(codes)`、`market_status()`、`sector_flow()`、`connect_flow()`、`flash_news()`、`policy_news()`、`read_announcements()`、`read_profile()`、`holdings()`。`watch_tech()` 对新增代码自动补拉，无需清缓存。

### 4.2 计算与编排层模块（新增文件）

| 模块 | 职责 |
|---|---|
| `src/fw/selection.py` | 读 `signals/registry.json`，按 lens 调接口算信号卡，执行 hash + numeric_delta 压缩，写 `signals/cards.json` / `state.json` |
| `src/fw/agent/selection.py` | 候选分批组装 prompt、解析 `selection_verdict`、按 sleeve 分组聚合 |
| `src/fw/flows/selection.py` | 6 个 Prefect task + `stock_selection` flow，复用 `deadline_guard` / `mirror_*` / `on_flow_failure` |
| `src/fw/store/watchlist.py` | 见 4.1，落盘与历史 |

### 4.3 Schema / 配置 / 提示词（纯新增文件）

- `schemas/universe.schema.json`、`selection_signal_card.schema.json`、`selection_verdict.schema.json`、`watchlist_history.schema.json`、**`execution_plan.schema.json`（新增：分批建仓/做T/分批兑现的计划状态）**
- `signals/registry.json`（选股 lens）、`signals/universe.json`（用户自定义行业/概念/补充代码池）
- `config/guards.json`（第 8 节守卫规则）
- `config/holding_horizon.json`（**新增**：执行计划台账，逐只记录两仓的兑现周期、预期收益、分批建仓/做T/分批兑现状态）
- `prompts/analyzers/select_*.v1.md`（每个 lens 一个，用户可持续优化）

### 4.4 需授权才能做的改动（本轮不执行）

`INTERFACES` 注册、`flows/deployments.py` 新 deployment、`flows/common.py` 守卫重构、`compute.py` / `engine/*` 的两仓 50/50 与兑现周期分支 —— 均为 `.py`，按 AGENTS.md 需用户单独授权。本轮**只改文档**，P0 阶段可只新增文件。

## 5. 选股决策机制（selection_verdict）

每只候选产出 `selection_verdict`（v0.2 的 `verdict` 分支扩展）：

```json
{
  "code": "600410",
  "decision": "select|reject|watch",
  "sleeve": "core|trade",
  "horizon_months": 3,
  "expected_return_pct": 35,
  "entry_zone": [10.5, 11.2],
  "plan_seed": {
    "target_position_yuan": 22000,
    "entry_tranches": 3,
    "t_pair_enabled": true,
    "exit_tranches": 2
  },
  "confidence": "high",
  "reason": "急跌末端放量启动，换手放大 7.8 倍、主力连续 3 日净流入，符合 3 个月兑现窗口",
  "evidence": ["select.weekly_return", "select.fund_flow", "select.weekly_turnover"],
  "risk_flags": ["PE TTM 为负，估值锚失效，依赖兑现纪律"]
}
```

- `sleeve` 由 `select.horizon_fit` + `horizon_months` 驱动：
  - **短线仓**：`sleeve=trade`、`horizon_months=3`、`expected_return_pct` 用 3 个月内幅度（江化微 +35%、华胜天成 +64% 属该档）。
  - **长线仓**：`sleeve=core`、`horizon_months=6|12`、`expected_return_pct` 用 6–12 个月区间预期。
- `plan_seed` 只是**计划种子**（目标仓位、分批数、是否做 T、退出批数），由 LLM 给出；系统据此创建执行计划，进入第 6 节的状态机。
- 系统汇总所有 `select`，**按 1:1 资金比例分别聚合两组候选**（各约 219,752 元额度，按 `account.json` 的总资产折算），各取所需只数，合计 20 只。
- `sleeve` 只是选股建议，实际买入时由盘前/盘中 `decision` 的 `action.sleeve` 写定，`validator.check()` 沿用现有枚举校验；**资金 1:1 的额度校验**需在聚合层按 `account.json` 总资产计算，属于执行层硬约束。

## 6. 执行计划状态机：分批建仓 / 做 T / 分批兑现

### 6.1 为什么必须是状态机，而不是单次买入

v0.6 的 `entry_zone` 只回答「在哪里买」，没回答「买不到怎么办、买到了以后怎么加、怎么降成本、怎么兑现」。真实交易里：

- 价格可能不到 entry_zone，需要**分批挂低吸**而不是一次填满；
- 建仓后信号可能转强（加仓）或转弱（暂停后续批次），需要**按信号变化调整**；
- 持有期可通过**做 T** 降成本或增厚收益，两仓都应允许（原「盘中长线仓只做 T」的旧规则随之取消）；
- 兑现有明确的**分批纪律**，达标先卖一部分、剩余看信号，而不是一次全清或达标不动。

因此每只入选标的创建一份**执行计划**，每次盘前/盘中/周度决策时，LLM 看到「计划当前状态 + 新信号」，决定本步执行哪一批动作。动作类型**沿用现有 `decision.schema.json` 的六种**（buy / sell / t_pair / hold / no_add / watch），不新增协议字段；`validator.check()` 照常做数量、整手、T+1 可卖、`t_pair` 两腿方向校验。

### 6.2 执行计划结构（`config/holding_horizon.json` 逐只记录）

```json
{
  "600410": {
    "sleeve": "trade",
    "horizon_months": 3,
    "horizon_end_date": "2027-01-30",
    "expected_return_pct": 35,
    "target_position_yuan": 22000,
    "status": "building",
    "entry": {
      "average_cost": 11.05,
      "filled_yuan": 7350,
      "filled_pct": 33.4,
      "tranches": [
        {"id": "e1", "target_yuan": 7300, "zone": [10.5, 11.2], "trigger": "回调到支撑且资金未转向", "status": "filled", "date": "2026-10-30"},
        {"id": "e2", "target_yuan": 7300, "zone": [10.8, 11.5], "trigger": "放量突破前高或资金连续 2 日净流入", "status": "pending"},
        {"id": "e3", "target_yuan": 7400, "zone": null, "trigger": "回踩 MA20 不破且板块仍在前 5", "status": "pending"}
      ]
    },
    "t_pair": {
      "enabled": true,
      "rule": "两腿价差 ≥ 往返手续费 + 0.5%；单次不超过持仓 20%",
      "lot": 100,
      "last_done": "2026-11-12"
    },
    "exit": {
      "trigger": "收益 ≥ 35% 或动量失效或到期",
      "tranches": [
        {"id": "x1", "at_return_pct": 35, "sell_pct": 50, "status": "pending"},
        {"id": "x2", "at_return_pct": 60, "sell_pct": 100, "status": "pending"}
      ]
    },
    "plan_version": 3,
    "last_review": "2026-11-28"
  }
}
```

### 6.3 阶段状态与转移条件

| 状态 | 含义 | 进入条件 | LLM 可做的动作 |
|---|---|---|---|
| `planning` | 已入选、未建仓 | 周度选股入选 | `buy`（首批）、`watch`（等价位）、`no_add`（暂缓） |
| `building` | 建仓中，部分批次已成交 | 至少 1 批成交且未达目标仓位 | `buy`（下一批）、`t_pair`、`hold`、`no_add`（信号转弱暂停） |
| `holding` | 目标仓位已建立 | 已建仓位 ≥ 目标 ×90% | `t_pair`、`hold`、`sell`（信号转弱减仓）、`no_add` |
| `exiting` | 开始兑现 | 达到收益阈值 / 动量失效 / 接近到期 | `sell`（下一批）、`t_pair`、`hold` |
| `closed` | 计划结束 | 全部退出或到期复盘结束 | 无（归档，不再进入决策上下文） |

状态由系统按已成交数量与收益**计算得出**（这是事实统计，不是决策），LLM 只决定「本步执行什么动作」。信号转强/转弱的判断归 LLM。

### 6.4 分批建仓规则

- 每只目标仓位按 `rules_params.json` 的 `position_cap` 与 1:1 额度约束，由 `plan_seed.target_position_yuan` 拆分 2–4 批；短线仓偏 2–3 批，长线仓偏 3–4 批。
- 每批声明 `zone`（价格区间）、`trigger`（信号条件）、`target_yuan`（金额），成交后写回 `status=filled` 与成交均价。
- **信号变化驱动**：下一批是否执行由 LLM 判断——若 `trigger` 满足则 `buy`；若信号转弱则 `no_add` 并把该批标为 `paused`；若价格远离 `zone` 则 `watch` 等价位。
- 单批数量经 `validator.check()` 按 `limits.max_buy_qty` 裁剪、整手取整；不因拆批而绕过买入上限。

### 6.5 做 T 规则（两仓通用，取消「长线仓才做 T」的旧限制）

- `t_pair` 输出 `zone`（高抛价）与 `back_zone`（回补价）两腿，数量相同，`validator` 校验两腿不重叠、方向明确、离现价 ≤15%。
- 价差必须覆盖**往返手续费 + 最小收益**（ETF 约 10 元 + 0.5%；A 股约 10 元 + 卖出额×0.052% + 0.5%），净收益不足的动作由 LLM 自行放弃，`validator` 不判断费用合理性（属分析决策）。
- 单次做 T 数量 ≤ 该标的持仓 20%，且受 `limits.max_sell_qty`（T+1 已推导）约束——当天买入的部分不能当天高抛。
- 长线仓做 T 只降成本、不改变 50/50 额度与持有周期；短线仓做 T 可增厚收益，但仍受 3 个月兑现窗口约束。

### 6.6 分批兑现规则（两仓通用）

| 阶段 | 短线仓（3 个月） | 长线仓（6–12 个月） |
|---|---|---|
| 第一批 | 收益 ≥ `expected_return_pct` → 卖 50% | 达到 6–12 个月目标区间下沿 → 卖 1/3 |
| 第二批 | 收益 ≥ 预期 ×1.6 或动量转弱 → 清剩余 | 达到目标区间上沿或收益达预期 → 卖 1/2 |
| 提前退出 | 跌破 MA20 / 资金转向 / 板块转冷 / 到期未达标 → 复盘退出 | 基本面恶化（业绩变脸、前提失效）→ 提前退出 |
| 计划关闭 | 全部卖出或到期复盘后 | 同左 |

每批兑现动作由 LLM 在对应时点决定是否执行（可因信号仍强而推迟），系统记录 `status`；`validator.check()` 做数量、整手、T+1 硬约束。兑现后资金回流到对应仓的额度池，供下一批建仓使用。

### 6.7 台账与上下文

- `config/holding_horizon.json` 存静态规则（兑现周期、预期收益、退出计划）；执行快照（每批 status、成交价、浮盈）写入 `data/daily/<日>/compute/execution_plan.json`，由 `DailyPack` 管理，与现有数据契约一致。
- 每次决策的上下文包新增一个区块「执行计划状态」：逐只显示 `status`、已建比例、待执行批次及其 trigger、做 T 约束、兑现进度。这是**事实状态**，供 LLM 决定下一步动作。
- 信号卡仍按 v0.2 的三档压缩传入；计划状态与账户/limits/硬约束一样**永远完整进入上下文**，不参与信息压缩。

## 7. 观察股落盘

- 新名单在一个事务里整体替换 fw.db 的 `watchlist` 表（落选的旧行置 `active=0` 保留可追溯；2026-11-30 前为 `data/watchlist/watchlist.csv`）。
- 列结构保持兼容：`代码,名称,行业,加入日期,来源,关注要点`；`来源` 写 `weekly-select-YYYYMMDD`，`关注要点` 写 sleeve、兑现周期与理由摘要。
- 同时写 `data/watchlist/history/<日期>.json`，记录候选、verdict、入选/淘汰原因、sleeve 与兑现预期，可回溯。
- 旧名单整体移除，不保留混合池；`sources/watchlist.watchlist()` 读取逻辑不变，盘前/盘中自动使用新名单。

## 8. `deadline_guard` 按任务类型差异化校验

### 8.1 现状问题

`flows/common.py:68-97` 把所有 flow 塞进同一套分支：force 全绕过 → intraday 单算 → 其余查 `DEADLINE_DEFAULT` → 非 maintenance 一律查交易日 → 三个 flow 按日去重；`weekly` 的「本周最后交易日」判断在 `flows.py:286`。靠白名单只会让条件继续散落。

### 8.2 目标形态：每类任务一张规则，集中配置在 `config/guards.json`

| 校验项 | 含义 | 可选值 |
|---|---|---|
| `calendar` | 运行日日历 | `trading_day` / `last_trading_day_of_week` / `saturday` / `any_day` |
| `trade_date` | 业务日期解析 | `run_day` / `prev_trading_day` |
| `window` | 截止与延迟 | `HH:MM` / `HH:MM+1` / `slot+5m` / `scheduled+10m` |
| `dedup` | 去重粒度 | `per_day` / `per_slot` / `per_week` / `none` |
| `precondition` | 前置条件 | 数据包就绪 / 前置 flow 完成 / universe 快照就绪 |
| `force` | force 放行的校验项 | 列表；未列出的校验项在 force 下仍执行 |

### 8.3 各任务的规则表

| flow | calendar | trade_date | window | dedup | precondition | force 放行 |
|---|---|---|---|---|---|---|
| `premarket` | `trading_day` | `run_day` | 截止 10:00；延迟 >计划+10min | `per_day` | 台账就绪 | calendar, window, dedup |
| `premarket_watchdog` | `trading_day` | `run_day` | 截止 09:20 | `none` | 当天无已完成的 premarket（从 flow 上移） | calendar, window, precondition |
| `intraday` | `trading_day` | `run_day` | 截止 `slot+5m`；延迟 >`slot+2m` | `per_slot` | 当日数据包就绪 | calendar, window, dedup |
| `close` | `trading_day` | `run_day` | 截止 06:00+1 | `per_day` | 15:05 快照就绪 | calendar, window, dedup |
| `weekly` | `last_trading_day_of_week`（从 `flows.py:286` 上移） | `run_day` | 截止 06:00+1 | `per_week` | 评估数据 + 兑现台账就绪 | calendar, window, dedup |
| `stock_selection` | `saturday` | `prev_trading_day` | 截止 23:59 | `per_week` | 上一交易日数据包 + universe 快照就绪 | calendar, window, dedup |
| `maintenance` | `any_day` | `run_day` | 截止 23:59 | `none` | 无 | — |

关键点：`stock_selection` 把「**运行日**是周六」与「**业务日期**是上一交易日」解耦——日历校验看运行日，数据就绪校验看业务日期。

### 8.4 实现形态

`deadline_guard()` 改为规则驱动的分发器：

```
rules = load_json("config/guards.json")[flow]
guard = Guard(..., checks={})
for name in ("calendar", "trade_date", "window", "dedup", "precondition"):
    if name in rules.get("force", []) and force:
        guard.checks[name] = ("bypassed", "force")
        continue
    guard.checks[name] = CHECKERS[name](rules[name], context)
    if not guard.checks[name].ok:
        return Guard(..., skip=True, reason=f"{name}: {guard.checks[name].why}")
```

- `Guard` 增加 `checks` 字段，每项结果写进 `job_runs.summary`，可审计「为什么这个时点被跳过」。
- 截止时间从 `config/guards.json` 读，兼容原 `config/system.json:deadlines`（过渡期优先 guards，缺失回退 deadlines）。
- flow 函数内不再重复写日历/去重判断（如 `flows.py:286` 的 weekly 检查），统一由守卫返回 skip。
- 未登记的新 flow 走默认规则 `any_day + 23:59 + none`，fail-safe 但不静默放行数据校验。

## 9. 与 v0.2 的衔接

- 选股 flow 复用 v0.2 的信号注册表、信息压缩三档、逐标的 verdict、聚合校验与信息层压缩原则。
- 选出的 20 只观察股自动进入盘前/盘中 `watchlist` 数据源；`watch_tech()` 对新增代码自动补拉，无缓存清理问题。
- 守卫规则表同时覆盖 v0.2 的 `premarket` / `intraday` / `close` / `weekly`，把散落的 flow 内判断收回一处。
- **旧短线仓的取消**：盘中不再以 `signals_engine` 触发器决定是否交易；触发器作为信号属性传入，由 LLM 自行判断。这是 v0.2 已确立的原则，本版只是把「旧短线仓」名下的旧逻辑彻底移除。
- 决策权原则不变：系统只做信息压缩、额度计算与执行层硬约束，是否分析、是否行动由 LLM 决定。

## 10. 实施阶段

| 阶段 | 内容 | 验收 |
|---|---|---|
| S0 | 新增 `signals/registry.json`、`signals/universe.json`、4 个 schema、analyzer 提示词、4 类新模块骨架（纯新增文件） | Registry 加载与信号卡生成正确 |
| S1 | 新增 `universe.py` + `batch.py` + `store/watchlist.py`，注册 INTERFACES（需授权改 `.py`） | 能拉全 A 列表，含 600410/603078；批量取数不触发熔断 |
| S2 | 新增 `stock_selection` flow + deployment + 守卫规则表（需授权） | 周六 10:00 能跑，trade_date 为上一交易日 |
| S3 | 观察股落盘 + history + 按 1:1 分组聚合 verdict | 20 只名单稳定、可回溯、两仓额度各约 50% |
| S4 | 执行计划状态机：建仓批次 / 做 T / 兑现批次台账与上下文区块（需授权改 `.py`） | 分批动作能逐步执行，状态随成交推进，`t_pair` 两腿与 T+1 校验通过 |
| S5 | 两仓重构：取消旧短线仓逻辑；`compute.py` / 提示词按 3 个月 / 6–12 个月分支（需授权） | 兑现台账能给出分批卖出建议，触发器不再决定是否交易 |
| S6 | 回放验证 | 用 2026-10-30 数据回放，江化微 / 华胜天成应入选短线仓并能分批建仓、做 T、分批兑现；`holdings.csv` 不被自动改 |

## 11. 风险

- **全市场接口被拦截**：东财 push2 可能 WAF 拦截；保留 `cache/universe/` 上次成功快照 + 明确告警，不用旧 watchlist 静默顶替。
- **动量策略追高**：10-30 华胜天成、江化微的关键是低位启动，信号里必须保留 `position_pct_from_high` 与换手放大双条件；11-27 涨停价追入应被位置过滤挡掉。
- **风格集中**：江化微 / 华胜天成都是无估值锚的高波动标的，同在 50% 短线仓内需单标的仓位上限与行业集中度约束。
- **分批计划失控**：状态机的 `status` 由系统按成交事实计算，但批次 trigger 是否满足、是否暂停由 LLM 判断；需防止 LLM 每次都把 `pending` 批次改为 `buy` 而绕过信号判断。缓解：批次 trigger 作为证据键进入 `evidence_index`，`reason` 必须引用；`plan_version` 变更写审计。
- **做 T 与 T+1 冲突**：当天买入部分不可当天高抛，`validator` 按 `limits.max_sell_qty` 裁剪；做 T 两腿数量必须一致，价差不足由 LLM 自行放弃（系统不判断费用合理性）。
- **兑现拖延**：分批兑现的第一批阈值由 LLM 判断执行，可能出现「达标但迟迟不卖」。缓解：兑现进度进入上下文与 `weekly` 复查，超阈值仍不卖须在 `reason` 说明并标 `overdue_exit` 标记。
- **资金 1:1 落地**：`rules_params.json` 是禁改文件且当前为 80/20；新比例需在方案获批后由人修改，或由新架构按 `account.json` 总资产在聚合层执行 50/50 额度校验，系统不自动改禁改文件。
- **守卫规则过度集中**：`config/guards.json` 成为所有 flow 的入口配置，写错会全量跳过；需要启动时校验规则完整性 + 默认 fail-safe。
- **AGENTS.md 约束**：`.py` / `config/*` 改动需用户单独授权；本轮只改设计文档，S0 可先落地新增文件。
