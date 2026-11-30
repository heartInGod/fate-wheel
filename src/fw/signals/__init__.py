"""分层信号（docs/refactor/staged_signals_design.md v0.2）。

registry   读 signals/registry.json，按 cadence 取启用的 lens
lenses     每个 lens 的确定性构造函数：数据 → 信号卡（facts / strength / direction / summary / evidence_keys）
compress   信息压缩 unchanged / brief / full（三档都进模型视野，只降 token，不替模型判断重要性）+ signal_state 审计
build      一次运行（盘前 / 盘中时点）的全部信号卡 → data/daily/<日>/signals/cards_<tag>.json
render     信号卡 → 上下文 Markdown
"""
