-- 实时盯盘（docs/refactor/realtime_monitor_design.md）：每条成立的盯盘事件，被哪次盘中分析带走，以及事后收益（校准阈值用）。
CREATE TABLE IF NOT EXISTS monitor_events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  trade_date TEXT NOT NULL, at TEXT NOT NULL,
  code TEXT NOT NULL,                   -- 证券代码 / 腾讯指数代码 / market（两市资金与涨跌家数）
  name TEXT, rule TEXT NOT NULL,
  side TEXT NOT NULL,                   -- buy（偏多）/ sell（偏空）
  trigger INTEGER NOT NULL,             -- 1：可单独拉起分析；0：只记录
  held INTEGER, price REAL, msg TEXT, metrics TEXT,
  run_id TEXT,                          -- 带走这条事件的盘中分析（定时或信号触发）
  ret_30m REAL, ret_close REAL, evaluated_at TEXT,   -- 事后 30 个交易分钟 / 收盘涨跌 %
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_monitor_events_day ON monitor_events(trade_date, id);
CREATE INDEX IF NOT EXISTS ix_monitor_events_run ON monitor_events(run_id);
