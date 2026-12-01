-- 个股建议已读（控制台持仓总览）：按 交易日 + 股票 + 动作 记；同股同动作当天之后的建议自动视为已读、不再推送
CREATE TABLE IF NOT EXISTS advice_reads (
  trade_date TEXT NOT NULL, code TEXT NOT NULL, action TEXT NOT NULL,
  read_at TEXT NOT NULL, by TEXT,
  PRIMARY KEY (trade_date, code, action)
);
