# 分层信号驱动的分步决策改造方案（v0.2）

## 0. 背景、不变量与决策权原则

当前盘前一次调用把 11 只持仓、108 个证据键、63 个标的的 limits、公告/资金/大盘等异构信息全部塞进约 18.7k token 的上下文，让模型在一个输出里同时完成「压缩信息 → 跨标的比较 → 生成动作」。本方案把它改成分层流水线：系统把数据变成信号卡并做**信息压缩**，LLM 分阶段感知、分析、决策，系统再把结论聚合成一次完整 decision 并复用现有校验器。

**决策权原则（v0.2 核心修正）**：

- 系统负责「算」：采集、压缩、数值计算、硬约束执行。
- LLM 负责「定」：是否分析、分析什么、是否行动、行动多少。
- 门控只做**信息压缩**，不做**决策裁剪**。任何「这只股票不需要分析」「现在不需要调用 LLM」「没有新信号所以无需决策」的判断都必须由 LLM 做出，系统不得代替。
- 唯一例外是**执行层硬约束**（`validator.check()` 的数量上限、整手、涨跌停、T+1、证据引用、同日方向冲突）。这些不是分析决策，而是安全边界，必须保留。

**其他不变量**：transcript 可离线重放；`DailyPack` schema 校验；通知去重与影子模式；业务日志只追加；`AGENTS.md` 禁止修改所有 `.py`、`datasources/`、`rules_params.json`、`data/config/*` 等——实施需用户对代码改动单独授权，P0 阶段可以先只新增文件。

## 1. 总体架构

```
L1 采集（不变）
  data/daily/<日>/{account,securities,market,news,archives,...}
        ↓
L2 信号层（新增，确定性）
  signals/cards.json   ← 每个 lens 的信号卡
  signals/state.json   ← 上次的哈希/强度，仅用于信息去重
        ↓ 信息压缩：unchanged / brief / full（三档都保留在模型视野内）
L3 分析层（新增，逐股、可并行，每次都调用 LLM）
  prompts/analyzers/<lens>.vN.md  ← 用户可持续优化的 LLM 分析逻辑
  analysis/<code>.json            ← stock_verdict
        ↓
L4 聚合层（改造）
  拼装完整 decision → 现有 validator.check() → 落库 → 只推可执行动作
```

## 2. 信号注册表（可扩展）

注册表放在新目录 `signals/registry.json`（不触碰被禁改的 `.py` 与 `config/`）。每条登记：

```json
{
  "id": "security.turnover_flow",
  "scope": "security",
  "lens": "换手率与资金流",
  "sources": ["securities/{code}.json:quote.turnover_rate", "fund_flow_5d", "fund_flow_today"],
  "cadence": ["intraday"],
  "analyzer": "prompts/analyzers/turnover_flow.v1.md",
  "compression": {
    "hash_fields": ["turnover_rate", "fund_flow_today.main_net"],
    "numeric_delta": {"turnover_rate_vs_ma20_pct": 50, "net_flow_reverse": true},
    "brief_strength": 0.35
  },
  "always_full": false,
  "enabled": true,
  "version": 1
}
```

用户增加新信号 = 新增一个 registry 条目 + 一个 analyzer 提示词 + 一个 `signal_card.schema.json` 的 lens 枚举值。**不改循环代码**。

### 2.1 推荐首批信号

| id | 范围 | 内容 | 时点 | 变化标记（仅用于压缩） |
|---|---|---|---|---|
| `market.index_trend_2m` | 大盘 | 指数两月走势、均线位置、量能 | 盘前/盘中 | 分档变化或周涨跌超 2% |
| `market.breadth` | 大盘 | 涨跌家数、成交额、宽度分档 | 盘前/盘中 | 分档变化或幅度 >10pp |
| `market.fund_flow` | 大盘 | 主力净额、北向、ETF 份额 | 盘中 | 方向反转或超阈值 |
| `market.sector_heat` | 大盘 | 板块资金排名、涨幅 ≥4% 的板块 | 盘中 | 进入前 5 或触发阈值 |
| `market.policy` | 大盘 | 政策快讯 | 盘前/盘中 | 新增且关键词命中 |
| `market.pulse` | 大盘 | 国家队脉搏 | 盘前 | 份额变化超阈值 |
| `security.announcement` | 个股 | 公告与事件、类别、关键词强度 | 盘前/盘中 | 新增公告 + 强度评分 |
| `security.trend_6m` | 个股 | 半年走势（250 日 K 压缩为趋势/位置/波动） | 盘前 | 均线关系或位置状态变化 |
| `security.turnover_flow` | 个股 | 换手率偏离 20 日均、量比、主力/融资净额 | 盘中 | 换手偏离 >50%、资金反向 |
| `security.tech_levels` | 个股 | 支撑压力穿越、动态阈值 | 盘前/盘中 | 价格穿越关键位 |
| `security.core_value` | 个股 | 估值分区、目标价空间 | 盘前/周度 | 分区变化 |
| `security.thesis` | 个股 | 前提状态、到期核实 | 盘前 | 状态变化或到期 |
| `security.trigger` | 个股 | 规则触发器（复用现有 `compute_intraday`） | 盘中 | `status=new/seen` 作为**信号属性**传入 |
| `security.risk` | 个股 | 停牌、溢价、风险上限 | 盘前/盘中 | 状态变化（`always_full=true`） |

大盘信号是共享前缀，所有个股分析复用同一份，可用 prompt cache 摊薄成本。

### 2.2 信号卡结构

```json
{
  "id": "sec.002558.announcement.20261128",
  "lens": "security.announcement",
  "code": "002558",
  "as_of": "2026-11-28T16:30:12+08:00",
  "compression": "unchanged|brief|full",
  "strength": 0.72,
  "direction": "positive|negative|neutral",
  "summary": "回购进展公告，金额处于预案区间上沿",
  "evidence_keys": ["ann.002558.20261128.a1"],
  "raw_ref": "archives.json#announcements[3]",
  "source_hash": "sha256:..."
}
```

## 3. 信息压缩（不是决策裁剪）

**关键区分**：

- **信息层压缩（保留）**：同一信号内容未变化时，不重复传原始全文，改传一行「未变化」标记 + `as_of`。目的是降低 token，**不是替模型判断重要性**。
- **决策层裁剪（在本版中移除）**：系统不再用「无新触发」「强度不足」「所有 lens 都 unchanged」等硬规则决定是否调用 LLM、是否分析某只股票、是否产出决策。

三档处理，**全部保留在模型视野内**：

1. **`unchanged`**：`source_hash` 未变且 `as_of` 未推进 → 传一行标记（如「公告：近 3 日无新增，as_of=2026-11-28T16:30」），不传全文。
2. **`brief`**：有新内容但强度低于 `brief_strength` → 传简短摘要卡（关键字段 + 强度分 + 原始引用），由 LLM 判断是否需要下钻。
3. **`full`**：强度达标或 `always_full=true` → 传完整卡，并可调用 analyzer。

约束与审计：

- 压缩**只作用于分析信号**；账户、持仓、limits、风险状态、硬约束摘要永远完整进入聚合层。
- 每次压缩决策写 `signal_state(trade_date, lens, code, hash, as_of, compression, strength, reason)`，transcript 记录摘要，可事后复核是否漏掉慢变量。
- 用 `hash_fields` + `numeric_delta` 双条件兜底慢变量；用户可设 `always_full=true` 强制完整传入。
- **一只股票所有 lens 都 `unchanged` 时，它仍以一行「无新信号」卡进入 LLM 上下文**，由 LLM 决定是 hold、watch 还是下钻——系统不写 `no_change` 来替代决策。

## 4. 逐股分析与聚合

**逐股调用**：Prefect `map` 并行处理**全部持仓与关注标的**（不再用硬规则筛选候选：持仓 + 自选 + 触发器标的中只选一部分）。单次输入 = 共享大盘卡 + 该股信号卡（含 unchanged 标记）+ 该股 limits + 盘前结论（盘中时），目标 2–5k token。LLM 通过 `request` 自行决定下钻哪些标的的原始明细，系统只提供只读函数。

**协议扩展**：`fw/turn` 的 `oneOf` 从二选一扩为四分支，仍然符合 oneOf 语义：

| 分支 | 用途 | 输出 |
|---|---|---|
| `request` | 下钻原始明细 | 现有只读函数 |
| `analyze` | 单个 lens 的 LLM 分析（可选，用户可优化提示词） | 结构化信号卡 |
| `verdict` | 单股结论 | `stock_verdict`：action/qty/zone/confidence/reason/evidence_keys/vs_system |
| `decision` | 最终全局决策 | 现有 `decision.schema.json`，**一次性完整提交** |

逐股 verdict 阶段产生的新证据键（如 `analysis.002558.trend6m`）回灌 observation，并合并进最终 validator 的 `evidence_index` 白名单。

**全局聚合**：系统把所有 verdict 拼成一份完整 decision，原样调用现有 `validator.check()`。跨股约束（同日方向冲突、组合风险预算、总买卖容量、做 T 两腿）在这里统一校验，不会因为拆股而失守。被拒的 verdict 直接丢弃，可选给该股一次修订机会（≤1 轮）。

**通知**：现有 `R.notify_text` 已经按 `ACTIONABLE` 过滤，只需把 `want=false` 的条件从「盘中无可执行建议」推广到所有任务：只有 `buy/sell/t_pair` 且 `qty>0` 的股票进入正文，`hold/no_add/watch` 只落库与日志。去重键沿用 `did`，影子模式不变。

## 5. 盘中分析（每个时点都调用 LLM）

**移除 0 LLM 调用的硬规则**。原 `intraday_quiet_log` 的「无新触发就不调 LLM」是系统替模型做了「无需决策」的判断，与本版决策权原则冲突，应删除（或降级为 LLM 明确产出「无操作」结论后的简版日志格式化工具，不再作为跳过调用的理由）。

每个盘中时点都执行完整决策：

- **输入**（全部为信号，不含决策指令）：
  - 盘前 verdict / advices（作为「开盘结论」，让 LLM 判断当前是否仍成立）
  - 全部持仓 + 关注的增量信号卡（`unchanged` 用一行标记，`full` 用完整卡）
  - 大盘增量卡（`connect_flow`、`sector_flow`、`breadth`）
  - 该时点的 `limits`（现价、可买卖数量、涨跌停、整手）
  - 触发器作为**信号属性**传入：`status=new/seen`、触发规则、价格变动幅度、EV——**不是门控条件**，LLM 自行决定是否采纳（`vs_system=agree/override`）
- **LLM 决策**：自行决定哪些标的下钻（`request`：公告、日 K、资金明细、时点快照）、哪些标的行动、哪些维持、是否与盘前一致；输出逐股 verdict，聚合层统一校验。
- **成本权衡（如实说明）**：18 个时点每次都调 LLM，调用次数与延迟上升。缓解手段是**信号卡压缩**（单次输入 2–5k token）、**大盘卡共享前缀 + prompt cache**、以及必要时调整时点密度——但**不用硬规则跳过决策**。这是「决策尽可能交给 LLM」的必要代价。

## 6. 数据与表变更

- 新数据集：`signals/cards.json`、`signals/state.json`、`analysis/<code>.json`、`compute/aggregate_context.json`。
- 新 schema：`signal_card.schema.json`、`stock_verdict.schema.json`；更新 `turn.schema.json`、`decision_context.schema.json` 的 lens 枚举。
- 新表：`signal_state`、`stock_verdicts`；`llm_calls` 增加 `stage` 字段区分 analyze/verdict/decision。
- 新目录：`signals/registry.json`、`prompts/analyzers/*.md`。

## 7. 实施阶段与验收

| 阶段 | 内容 | 验收 |
|---|---|---|
| P0 | 信号注册表 + 信号卡；上下文改渲染卡，保留旧路径开关 | 单次输入 token 降 ≥40%，关键信号不丢失 |
| P1 | 信息压缩 + `signal_state` 审计 | unchanged 信号不传全文；**LLM 调用次数不因压缩而减少** |
| P2 | 逐股 verdict + 全局聚合并行 | 跨股冲突 0 漏检，rejected 率不升；全部持仓都进入 LLM 视野 |
| P3 | 盘中增量链路，复用盘前结论 | **18 个时点均有 LLM 决策记录**；无硬规则跳过；触发器仅作为信号 |
| P4 | 用户可编辑 analyzer 提示词；A/B 回放 | 复杂行情下 evidence 命中率、理由质量提升 |

A/B 用同一交易日数据回放一步式与分步式，对比：`rejected/clipped` 率、`override_reason` 质量、evidence 命中率、输入/输出 token 与耗时、LLM 调用次数。

## 8. 风险

- **调用频率与成本上升**：18 个盘中时点每次都调 LLM。缓解：信号卡压缩到 2–5k token、共享大盘卡用 prompt cache、必要时调整时点密度；不以硬规则跳过决策来省钱。
- **信息压缩漏慢变量**：用哈希 + 数值双阈值 + `always_full` 白名单兜底；所有 unchanged 标记带 `as_of`，LLM 可据此要求下钻。
- **逐股丢失全局视野**：全局聚合层重建 limits/sent/组合风险，validator 不变。
- **合规**：所有 `.py` 改动需用户授权；P0 只新增文件即可落地。
