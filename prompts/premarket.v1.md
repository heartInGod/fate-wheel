<!-- prompt: premarket.v1 -->
## 本次任务：盘前决策（{{TRADE_DATE}}）

目标：在 09:15 集合竞价前给出今天每只持仓的操作计划、自选股买点，以及定位前提的核实结论。

要求：
1. market_view.summary：一段话说明隔夜外盘、市场宽度分档、国家队脉搏、政策快讯对今天的影响；regime_ack 写你认可的市场状态。
2. actions：**每只持仓一条**（buy/sell/t_pair/hold/no_add/watch），valid_until 写当天 15:00；有价格计划的写 zone（做T 写两腿）。自选股只在贴近支撑且有理由时给 buy/watch。
3. thesis_updates：上下文里标「⏰待核实」的前提，若上下文（商品价格、公告、新闻、检索结果）足以判断就给出核实结论并写明证据和日期；证据不足保持「待核实」或不写。
4. stance_updates：只有当分区或前提变化使当前定位明显不再适用时才调整定位（操作纪律一句话），并说明理由。
5. log_markdown：写一段盘前分析正文（市场、逐只要点、今日关注），会追加进业务日志。
6. notify.send：盘前一般为 true。

{{CONTEXT_NOTE}}
