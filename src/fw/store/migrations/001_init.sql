-- 001：一期表结构（docs/refactor/agent_system_design.md 第 7.2 节）
-- 金额 REAL（元）、日期 TEXT（ISO 8601）、数量 INTEGER/REAL（ETF 份额可能非整百，按 REAL 存）

CREATE TABLE IF NOT EXISTS meta (
  key TEXT PRIMARY KEY, value TEXT, updated_at TEXT NOT NULL
);

-- 标的主数据
CREATE TABLE IF NOT EXISTS securities (
  code TEXT PRIMARY KEY, name TEXT, market TEXT,          -- sh/sz/hk
  kind TEXT,                                              -- stock/etf/qdii_etf/hk_stock
  market_type TEXT,                                       -- holdings.csv「市场」列原文
  currency TEXT NOT NULL DEFAULT 'CNY', lot INTEGER NOT NULL DEFAULT 100,
  t_plus INTEGER NOT NULL DEFAULT 1, updated_at TEXT NOT NULL
);

-- 成交流水（持仓变化依据，只增；更正用冲销记录）
CREATE TABLE IF NOT EXISTS operations (
  id INTEGER PRIMARY KEY, trade_date TEXT NOT NULL, trade_time TEXT,
  side TEXT NOT NULL CHECK (side IN ('buy','sell')), op_text TEXT,
  code TEXT NOT NULL, code_raw TEXT, name TEXT,
  qty REAL NOT NULL CHECK (qty > 0), price REAL, fee REAL,
  decision_id TEXT, advice_id TEXT,
  note TEXT, source TEXT NOT NULL DEFAULT 'manual', created_at TEXT NOT NULL, created_by TEXT
);
CREATE INDEX IF NOT EXISTS ix_operations_code_date ON operations(code, trade_date);

-- 持仓（券商对账快照；可用数量由 available_base + operations 推导）
CREATE TABLE IF NOT EXISTS holdings (
  code TEXT PRIMARY KEY, code_raw TEXT, name TEXT, market_type TEXT,
  shares REAL NOT NULL, available_base REAL NOT NULL, base_date TEXT,
  cost REAL, currency TEXT DEFAULT 'CNY', stance TEXT,
  sleeve TEXT CHECK (sleeve IN ('core','trade') OR sleeve IS NULL),
  position INTEGER NOT NULL DEFAULT 0,                    -- 保持 CSV 行序
  updated_at TEXT NOT NULL, updated_by TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS holdings_history (
  id INTEGER PRIMARY KEY, code TEXT, snapshot_json TEXT, changed_at TEXT, changed_by TEXT, reason TEXT
);

-- 账户快照（同一天可能多行，按 id 取最新）
CREATE TABLE IF NOT EXISTS account_snapshots (
  id INTEGER PRIMARY KEY, as_of_date TEXT NOT NULL, total_assets REAL, market_value REAL, cash REAL,
  float_pnl REAL, position_ratio TEXT, source TEXT NOT NULL,   -- csv/broker/manual/derived
  confirmed INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL, created_by TEXT
);

-- 自选股
CREATE TABLE IF NOT EXISTS watchlist (
  code TEXT PRIMARY KEY, code_raw TEXT, name TEXT, industry TEXT, added_date TEXT, source TEXT,
  focus TEXT, active INTEGER NOT NULL DEFAULT 1, position INTEGER NOT NULL DEFAULT 0
);

-- 定位（有版本，可撤回）
CREATE TABLE IF NOT EXISTS stances (
  id INTEGER PRIMARY KEY, code TEXT NOT NULL, stance TEXT NOT NULL, prev_stance TEXT, reason TEXT,
  decided_by TEXT NOT NULL, decision_id TEXT, valid_from TEXT NOT NULL, valid_to TEXT,
  status TEXT NOT NULL DEFAULT 'applied',                 -- proposed/applied/reverted/rejected
  source TEXT NOT NULL DEFAULT 'thesis.json'
);
CREATE INDEX IF NOT EXISTS ix_stances_code ON stances(code, valid_from);

-- 定位前提与核实历史
CREATE TABLE IF NOT EXISTS premises (
  code TEXT NOT NULL, pid TEXT NOT NULL, text TEXT NOT NULL,
  kind TEXT, supports TEXT, query TEXT, status TEXT NOT NULL,
  since TEXT, checked TEXT, evidence TEXT, source TEXT, ttl_days INTEGER,
  archived INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (code, pid)
);
CREATE TABLE IF NOT EXISTS premise_checks (
  id INTEGER PRIMARY KEY, code TEXT, pid TEXT, old_status TEXT, new_status TEXT,
  evidence TEXT, source TEXT, checked_at TEXT, by TEXT, decision_id TEXT
);
CREATE TABLE IF NOT EXISTS commodity_links (code TEXT, series_id TEXT, PRIMARY KEY (code, series_id));
CREATE TABLE IF NOT EXISTS risk_contracts (code TEXT PRIMARY KEY, contract_json TEXT, updated_at TEXT);

-- 决策（一次决策任务一行）与拆分后的建议
CREATE TABLE IF NOT EXISTS decisions (
  id TEXT PRIMARY KEY, task TEXT NOT NULL, trade_date TEXT NOT NULL, slot TEXT,
  run_id TEXT, llm_call_id TEXT,
  context_sha256 TEXT, prompt_version TEXT,
  payload TEXT,                                -- 完整 Decision JSON（无决策时为 NULL）
  status TEXT NOT NULL,                        -- ok/partial/invalid/no_decision
  late_tag INTEGER NOT NULL DEFAULT 0, degraded TEXT, error TEXT,
  created_at TEXT NOT NULL,
  UNIQUE (task, trade_date, slot)
);
CREATE TABLE IF NOT EXISTS advices (
  id TEXT PRIMARY KEY, decision_id TEXT NOT NULL REFERENCES decisions(id),
  trade_date TEXT, code TEXT NOT NULL, name TEXT, action TEXT NOT NULL, sleeve TEXT, qty REAL,
  zone_lo REAL, zone_hi REAL, back_lo REAL, back_hi REAL, valid_until TEXT,
  confidence TEXT, vs_system TEXT, override_reason TEXT, reason TEXT, evidence TEXT,
  validation TEXT NOT NULL,                    -- pass/clipped/rejected
  validation_note TEXT, flags TEXT, qty_before_clip REAL,
  sent INTEGER NOT NULL DEFAULT 0, filled_qty REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS ix_advices_code_date ON advices(code, trade_date);

-- 系统规则触发（原「规则候选」，作为证据保留；legacy 为旧 signals jsonl 导入）
CREATE TABLE IF NOT EXISTS triggers (
  id TEXT PRIMARY KEY, trade_date TEXT, slot TEXT, code TEXT, rule TEXT, type TEXT,
  direction INTEGER, price REAL, detail TEXT, ev_json TEXT, source TEXT, created_at TEXT
);
CREATE INDEX IF NOT EXISTS ix_triggers_date ON triggers(trade_date, slot);
CREATE TABLE IF NOT EXISTS legacy_signal_events (
  id INTEGER PRIMARY KEY, trade_date TEXT NOT NULL, line_no INTEGER NOT NULL, event TEXT, signal_id TEXT,
  payload TEXT NOT NULL, UNIQUE (trade_date, line_no)
);

-- 收盘评估
CREATE TABLE IF NOT EXISTS evaluations (
  advice_id TEXT PRIMARY KEY, eval_date TEXT,
  touched INTEGER, fill_price REAL, close_edge REAL, excess REAL,
  t1 REAL, t3 REAL, t5 REAL, result TEXT, detail TEXT
);

-- 系统运行数据：Prefect flow run 的业务镜像（步骤级状态以 Prefect 为准）
CREATE TABLE IF NOT EXISTS job_runs (
  run_id TEXT PRIMARY KEY, flow TEXT NOT NULL, deployment TEXT, trade_date TEXT, scheduled_at TEXT,
  started_at TEXT, ended_at TEXT, status TEXT NOT NULL,   -- running/completed/failed/skipped
  late_tag INTEGER NOT NULL DEFAULT 0, degraded TEXT, summary TEXT
);
CREATE INDEX IF NOT EXISTS ix_job_runs_date ON job_runs(trade_date, flow);
CREATE TABLE IF NOT EXISTS datasets (
  trade_date TEXT, name TEXT, path TEXT, schema_id TEXT, schema_version INTEGER,
  as_of TEXT, generated_at TEXT, sha256 TEXT, status TEXT, error_count INTEGER, critical INTEGER, run_id TEXT,
  PRIMARY KEY (trade_date, name)
);
CREATE TABLE IF NOT EXISTS llm_calls (
  id TEXT PRIMARY KEY, run_id TEXT, task TEXT, trade_date TEXT, provider TEXT, model TEXT,
  steps INTEGER, requests INTEGER, invalid_outputs INTEGER, revisions INTEGER,
  input_tokens INTEGER, output_tokens INTEGER, cache_read_tokens INTEGER, cost_usd REAL, latency_ms INTEGER,
  status TEXT, error TEXT, transcript_path TEXT, created_at TEXT
);
CREATE TABLE IF NOT EXISTS notifications (
  id INTEGER PRIMARY KEY, channel TEXT, kind TEXT,          -- advice/system/review
  decision_id TEXT, dedup_key TEXT, body_sha256 TEXT, body TEXT, status TEXT, error TEXT, sent_at TEXT,
  UNIQUE (dedup_key)
);
CREATE TABLE IF NOT EXISTS research_items (
  id TEXT PRIMARY KEY, trade_date TEXT, kind TEXT, question TEXT, status TEXT,
  path TEXT, sources_ok INTEGER, sources_bad INTEGER, tools_json TEXT, tokens INTEGER, error TEXT, created_at TEXT
);
