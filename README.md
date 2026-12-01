# fate-wheel —— 自动进化的 AI 证券经理

> 后台常驻的持仓分析与决策系统：Python 采集数据、算事实与上限，大模型做决策，校验器守住硬约束，飞书（可切微信）把结论推到手机。**只给建议、不自动下单。**

## 一、产品能力

| 能力 | 说明 |
|---|---|
| 数据分析 | 自动采集行情、资金流、公告、新闻、估值、行业景气、政策信号，多源聚合、官方优先 |
| 盘前计划 | 每个交易日盘前给出市场判断、逐只持仓的操作区间与数量，核实持仓前提 |
| 盘中盯盘 | 9:30–15:00 每 15 分钟扫描；只有出现新触发（规则候选、持仓日内涨跌超 ±5% 等）才调用模型，有可执行建议才提醒 |
| 收盘复盘 | 给每条建议打分、校准次日阈值，模型复盘并维护经验文档 |
| 仓位管理 | 两仓制：长线仓按估值目标价低买高卖，交易仓量化短线低频操作；组合风险预算（当前只提示不裁剪） |

## 二、架构：系统算，模型定

```
数据源 ─► 采集 ─► 当日数据包 ─► 计算 ─► 数据门 ─► 上下文包 ─► LLM 决策循环 ─► 校验器 ─► 落库 / 日志 / 通知
fw.sources  fw.collectors  data/daily   fw.compute         fw.agent.context  fw.llm.loop   fw.agent.validator
                                         └ fw.engine（规则引擎、估值、组合风险）       ▲ 只读函数按需取数
编排：单进程后台 fw-daemon（APScheduler + 进程内 Runner + 控制台网页，systemd 常驻）   存储：SQLite ~/db/fate-wheel/fw.db + 文件
```

- **系统只算事实、状态、上限和证据**：每只标的的 `max_buy_qty` / `max_sell_qty`、触发器、风险标记都由 Python 算好；旧规则引擎的结论作为 `system_lean` 供模型对照。
- **模型是唯一决策者**：只输出符合 schema 的 Decision JSON，可以多步请求只读数据，每条理由必须引用上下文里的证据键。
- **校验器保证硬约束**：超上限裁剪、违规拒绝并要求模型修改、引用不存在的证据会被标记；组合风险超预算只提示。
- **可评估、可复盘**：建议、校验结果、LLM 用量全部落库；收盘评估每条建议，`calibrate` 用近约 40 个交易日回放校准阈值。

设计细节见 `docs/refactor/agent_system_design.md`，业务规则口径见 `docs/rules.md`，数据接口见 `docs/data_sources.md`。

## 三、目录

```
main.py              统一入口（WSL 里用包装命令 fw）
src/fw/              全部代码
  sources/  engine/  collectors.py  compute.py  daily.py  schema.py
  llm/  agent/  flows/  store/  daemon.py  control.py  webapp.py  jobs.py  cli.py  notify.py  console.py  tools/  util/
src/tests/           单元测试（离线）
prompts/  schemas/   决策 prompt 与 JSON Schema（schemas 由 setup/gen_schemas.py 生成）
config/              system.json（运行模式）llm.json（模型）holidays.json（休市日）notify.json（通知渠道）
data/                台账 portfolio/、规则参数 config/、日志 report/、数据包 daily/、fw.db（不入库）
setup/               install.sh、systemd 单元、部署说明、微信桥接
web/                 控制台页面（console.html + app.js + settings.js + style.css），由后台 fw-daemon 提供
docs/                方案、业务规则、数据接口
```

## 四、调度（`src/fw/flows/schedule.py`，Asia/Shanghai；改了要重启后台）

| flow | 时间 | 内容 |
|---|---|---|
| premarket | 工作日 06:30（决策不早于 08:45，截止 10:00） | 同步台账 → 采集 → 计算 → 数据门 → 联网检索 → 上下文 → 决策 → 通知 |
| premarket_watchdog | 工作日 08:40 | 当天没有盘前运行记录就补触发 |
| intraday | 9:30–11:30、13:00–15:00 每 15 分钟 | 采集 → 计算 → 信号卡 → 逐股结论 → 聚合决策（每个时点都调用模型；日志写全部信号，飞书只发信号变化与操作建议，两者都没有就不发） |
| close | 工作日 15:05 | 建议评估 → evaluate → calibrate → 模型复盘 |
| weekly | 本周最后一个交易日 17:00 | core review → 周报（含执行计划复盘） |
| stock_selection | 每周六 10:00 | 全市场候选 → 日 K 信号 → 模型初筛 → 下钻 → 逐只结论 → 选 20 只写观察池与执行计划 |
| maintenance | 每天 20:00 | 备份 fw.db、清理日志与数据包、schema 自检 |

## 五、快速开始

```bash
bash setup/install.sh --systemd     # 依赖、数据库、systemd 服务 fw-daemon、fw 包装命令
fw start                            # 启动后台 fw-daemon（调度 + 作业 + 控制台网页，一个进程）；已在运行则重启
fw stop                             # 关闭后台
fw view                             # 打开控制台 http://127.0.0.1:8765（数据由后台接口实时读取）
fw ctl status                       # 今天的运行与步骤、下次触发、暂停开关、后台心跳、通知、LLM 用量
fw ctl run premarket --force        # 手动跑一次盘前（写命令队列，后台立即执行）
fw ctl decisions                    # 当天决策与校验结果
fw test                             # 离线单元测试
```

LLM 配置放在 `~/.config/fate-wheel/env`（权限 600），详见 `setup/README.md`。控制台：`fw view`（前端经 `/api/console/*` 接口向后台取数，后端每次请求现读本地数据）；「系统配置」页签编辑运行配置、规则参数、选股与信号配置，「服务运维」页签看调度与运行步骤、手动触发、暂停 / 恢复定时（说明见 `setup/README.md`「控制台」）。页面必须经后台打开。

> ⚠️ 所有提醒仅供个人研究参考，不构成投资建议；系统不自动下单。
