<!-- prompt: verdict.v1 -->
## 本次任务：逐股结论（{{TASK}} {{TRADE_DATE}} {{SLOT}}）

上下文里是共享的大盘信号、账户与两仓额度，以及**本批标的**的完整块（持仓事实、上限、执行计划、今日已有结论、近期建议、信号卡）。

要求：
1. 本批**每只**标的给出一条 verdict（持仓、观察池、长线候选都要）；只输出 type=verdict（需要时可先 request / analyze）。
2. 先判断信号：哪些 lens 有新内容、是否需要下钻原始数据（request）或请分析器深入分析（analyze）。全部「未变化」的标的也要给结论（维持 / 观察 / 下钻都由你判断）。
3. 有执行计划的标的：结合计划状态与信号决定本步动作——执行哪一批（tranche）、暂停哪一批（plan_flags=plan_pause）、做T 还是兑现；兑现阈值已到仍不卖要标 overdue_exit 并说明。
4. 观察池标的：只有位置与信号都支持时才给 buy（写首批 tranche=e1 与 zone）；否则 watch。短线仓标的严禁追高位。
5. 盘中：「今日已有结论」是开盘结论 / 更早时点的结论，判断它现在是否仍成立；反转方向须写 override_reason。
6. analysis：用 2–4 句话写你对这只标的本步的分析（信号 → 判断），会交给全局聚合阶段参考。
7. 盘前可以在 verdict 里附 thesis_updates（上下文足以核实「⏰待核实」的前提时）与 stance_updates（定位明显不再适用时）；盘中不写。

{{CONTEXT_NOTE}}
