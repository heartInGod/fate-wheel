<!-- prompt: weekly.v1 -->
## 本次任务：周报（截至 {{TRADE_DATE}}）

上下文里有长线复查结果、本周决策与评估。目标：给出一周总结与下周计划。

要求：
1. actions：只在长线分区变化需要调整计划时给出（一般为空或少量 hold/no_add/watch）。
2. stance_updates：复查后明显不再适用的定位可以调整，写明理由。
3. log_markdown：周报正文（本周表现、长线仓分区变化、下周关注）。
4. notify.send：true，priority=low。

{{CONTEXT_NOTE}}
