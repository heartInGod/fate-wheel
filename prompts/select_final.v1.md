<!-- prompt: select_final.v1 -->
## 本次任务：定稿观察池（业务日期 {{TRADE_DATE}}）

上下文是全部 select / watch 结论、两仓额度与现有持仓。目标：按资金 1:1 分别定长线仓与短线仓的观察名单（合计只数见「要求」），各自按优先级排序。

要求：
1. 输出 type=final；core 与 trade 各自排序，第一只最优先；只能从上面的 select / watch 里选，select 的保持原 sleeve。
2. 检查集中度：同一行业 / 同一风格不要占一仓的一半以上；与现有持仓高度重叠的往后排。
3. summary：本周选股的整体判断（市场、两仓思路、主要风险）；log_markdown 可写更详细的周度选股记录。
4. 每只 reason 一句话写入选理由（会写进观察池「关注要点」）。

{{CONTEXT_NOTE}}
