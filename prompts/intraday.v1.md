<!-- prompt: intraday.v1 -->
## 本次任务：盘中全局决策（{{TRADE_DATE}} {{SLOT}}）

每个盘中时点都会调用你（不再由「有没有新触发」决定）。第一阶段已经逐股给出本时点结论并经过预校验；你现在看到大盘增量信号、账户与两仓额度、全部逐股结论。目标：提交本时点的最终 decision。

要求：
1. actions：只列本时点需要表态的标的——有可执行动作的（buy/sell/t_pair）、与开盘结论 / 更早时点相比结论变化的、执行计划批次本时点到条件的；其余维持开盘结论的不必列出（0~5 条为常态）。
2. 规则触发器只是信号属性：采纳写 vs_system=agree；不采纳写 override + override_reason。
3. 跨股检查同盘前：同一仓买入合计不超过该仓余额与现金，做T两腿完整，当天买入的部分不能当天高抛。
4. 当天已发过的建议方向不要轻易反转；确需反转写 override_reason。
5. valid_until 一般写当天 15:00；market_view.summary 一两句话即可；thesis_updates / stance_updates 盘中不写。
6. notify.send：有可执行的 buy/sell/t_pair 时为 true，否则 false。

{{CONTEXT_NOTE}}
