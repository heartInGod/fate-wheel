-- 单进程后台（docs/refactor/single_process_daemon_design.md 3.5）：步骤级运行记录、命令队列、暂停开关。
-- 运行状态唯一真源是本库：job_runs（每次运行）+ job_steps（每步每次尝试）；不再有 Prefect 的状态库。
CREATE TABLE IF NOT EXISTS job_steps (
  run_id TEXT NOT NULL, step TEXT NOT NULL, attempt INTEGER NOT NULL,
  status TEXT NOT NULL,                 -- running/completed/failed/skipped/timeout/cancelled/crashed
  started_at TEXT, ended_at TEXT, timeout_s INTEGER,
  error TEXT, summary TEXT,
  PRIMARY KEY (run_id, step, attempt)
);
CREATE INDEX IF NOT EXISTS ix_job_steps_started ON job_steps(started_at);

-- fw ctl / 控制台 → daemon 的命令（daemon 每秒消费一次）。action：run / pause / resume
CREATE TABLE IF NOT EXISTS job_commands (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  job TEXT NOT NULL, action TEXT NOT NULL, payload TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'pending',  -- pending/running/done/failed
  created_at TEXT NOT NULL, started_at TEXT, finished_at TEXT, result TEXT, error TEXT
);
CREATE INDEX IF NOT EXISTS ix_job_commands_status ON job_commands(status, id);

CREATE TABLE IF NOT EXISTS job_control (
  job TEXT PRIMARY KEY, paused INTEGER NOT NULL DEFAULT 0,
  updated_at TEXT NOT NULL
);

-- ALTER 不能写成 IF NOT EXISTS：放在最后，前面的语句都可重复执行
ALTER TABLE job_runs ADD COLUMN trigger TEXT;      -- cron/catchup/watchdog/manual/console
ALTER TABLE job_runs ADD COLUMN phase TEXT;        -- premarket：prepare/decide（重启后只补跑决策阶段）
