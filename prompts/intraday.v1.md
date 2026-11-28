<!-- prompt: intraday.v1 -->
## 本次任务：盘中决策（{{TRADE_DATE}} {{SLOT}}）

本时点有新的规则触发或持仓异动，系统才调用你。目标：判断这些触发是否值得现在操作。

要求：
1. 只对「触发器」里 status=new 的标的和异动标的给出 actions（0~3 条为常态）；其他持仓不需要列出。
2. 每条触发器你都要表态：采纳就给出 buy/sell/t_pair（vs_system=agree）；不采纳就给 hold/watch 并写 vs_system=override + override_reason（例如公告利空导致支撑失效、板块资金大幅流出、量能不配合）。
3. 做T 必须两腿写全；长线仓盘中只做T，不加仓/减仓（风险契约触发的除外）。
4. 当天盘前已发过的建议方向不要轻易反转；确需反转写 override_reason。
5. valid_until 一般写当天 15:00；market_view.summary 一两句话即可。
6. notify.send：有可执行的 buy/sell/t_pair 时为 true，否则 false。
7. thesis_updates / stance_updates 盘中不写。

{{CONTEXT_NOTE}}
