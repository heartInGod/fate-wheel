-- 002：分层信号（v0.2）与周度选股 / 执行计划（v0.7）
-- signal_state：每次信息压缩的判定（审计「为什么这条信号只传了一行」）
CREATE TABLE IF NOT EXISTS signal_state (
  id INTEGER PRIMARY KEY, trade_date TEXT NOT NULL, run_tag TEXT NOT NULL,   -- premarket / 1015 / select
  lens TEXT NOT NULL, code TEXT NOT NULL DEFAULT '',                        -- 大盘信号 code 为空
  hash TEXT, as_of TEXT, compression TEXT NOT NULL,                         -- unchanged / brief / full
  strength REAL, reason TEXT, created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_signal_state_key ON signal_state(lens, code, trade_date);

-- stock_verdicts：逐股结论（聚合前的原始 verdict，聚合后的结果在 advices）
CREATE TABLE IF NOT EXISTS stock_verdicts (
  id TEXT PRIMARY KEY, trade_date TEXT NOT NULL, task TEXT NOT NULL, slot TEXT, run_id TEXT,
  code TEXT NOT NULL, action TEXT, payload TEXT NOT NULL, status TEXT NOT NULL,   -- ok / failed
  llm_call_id TEXT, error TEXT, created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_stock_verdicts_date ON stock_verdicts(trade_date, task, slot);

-- selection_verdicts：周度选股的逐只结论
CREATE TABLE IF NOT EXISTS selection_verdicts (
  id TEXT PRIMARY KEY, select_date TEXT NOT NULL, trade_date TEXT NOT NULL, code TEXT NOT NULL,
  decision TEXT NOT NULL, sleeve TEXT, payload TEXT NOT NULL, final INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_selection_verdicts_date ON selection_verdicts(select_date);

-- plan_audit：执行计划的变更（新建 / 批次状态 / 版本）
CREATE TABLE IF NOT EXISTS plan_audit (
  id INTEGER PRIMARY KEY, code TEXT NOT NULL, plan_version INTEGER, op TEXT NOT NULL,
  detail TEXT, by TEXT, created_at TEXT NOT NULL
);

ALTER TABLE llm_calls ADD COLUMN stage TEXT;   -- verdict / analyze / decision / select_screen / select_verdict / select_final
