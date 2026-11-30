<!-- prompt: select_verdict.v1 -->
## 本次任务：逐只选股结论（业务日期 {{TRADE_DATE}}）

上下文是本批下钻标的的完整选股信号卡（含资金流、两融、公告、公司资料）。可以 request 补看日 K（get_kline）、公告（read_announcement）、资料（read_profile），或 analyze 某个信号。

要求：
1. 输出 type=selection，本批**每只一条**：select（入选，写全 sleeve / horizon_months / expected_return_pct / entry_zone / plan_seed / confidence）、watch（有看点但时机不到）、reject（不选，reason 写原因）。
2. 先看信号卡 select.theme 的线索是否站得住（强势行业是否仍在走强、超跌是否止跌且业绩没坏、新情绪是否有量能与资金配合、政策是否真能落到这家公司），再判断位置（低位启动还是高位追涨）与驱动（只有短期催化 → 短线 3 个月；有 6–12 个月持续驱动 → 长线）。
3. plan_seed：短线 2–3 批建仓、2 批兑现；长线 3–4 批建仓、2–3 批兑现；t_pair_enabled 两仓都可以。
4. risk_flags 写清楚估值锚、波动、流动性、事件风险。

{{CONTEXT_NOTE}}
