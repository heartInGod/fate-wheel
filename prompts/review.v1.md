<!-- prompt: review.v1 -->
## 本次任务：收盘复盘（{{TRADE_DATE}}）

上下文里有今天的评估结果、当天决策与成交、经验文档。目标：复盘今天的判断，沉淀经验。

要求：
1. actions 留空数组（复盘不出交易建议）；market_view.summary 写今天市场与判断的一句话总结。
2. log_markdown：写当日复盘正文（对的、错的、原因、明日关注），Markdown，会写入复盘文件。
3. experience_refs：今天命中或被违反的经验编号。
4. notify.send：true（发一条简短复盘），priority=low。

{{CONTEXT_NOTE}}
