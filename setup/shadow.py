#!/usr/bin/env python3
"""P4 影子验证工具（docs/refactor/single_process_daemon_design.md 第 4、6 节）：新后台与线上旧系统并行，只记录不通知。

影子后台从本 worktree 运行（ROOT = worktree），用自己的 fw.db / 数据包 / 日志，mode=shadow（通知只记库），端口 8766。
不与线上共用 fw.db：两边按天去重会互相看到对方的「已完成」，影子先跑完会让线上盘前被跳过。
台账与人维护的配置由 sync 从线上单向复制（cron 每 15 分钟），影子后台从不写线上任何文件。

  .venv/bin/python setup/shadow.py init      建影子配置、用线上库的在线备份建影子库、复制数据目录（已存在则不覆盖库）
  .venv/bin/python setup/shadow.py sync      线上 → 影子：台账表 + data/{portfolio,config,derived,watchlist,experience}
  .venv/bin/python setup/shadow.py compare [日期]   对比两边当天的运行、时点偏差、决策与通知；写 data/shadow/compare/<日期>.md

线上目录默认 /home/fox/projects/fate-wheel，环境变量 FW_LIVE_ROOT 可改。
"""
from __future__ import annotations

import datetime as dt
import json
import os
import shutil
import sqlite3
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LIVE = os.environ.get("FW_LIVE_ROOT", "/home/fox/projects/fate-wheel")
CFG = os.path.join(ROOT, "data", "system.shadow.json")
SHADOW_DB = os.path.join(ROOT, "data", "shadow", "fw.db")


def _live_db() -> str:
    """线上库位置：读线上 config/system.json 的 db_path（~ 展开；相对路径相对线上目录）。"""
    try:
        p = json.load(open(os.path.join(LIVE, "config", "system.json"), encoding="utf-8")).get("db_path")
    except OSError:
        p = None
    p = os.path.expanduser(p or "~/db/fate-wheel/fw.db")
    return p if os.path.isabs(p) else os.path.join(LIVE, p)


LIVE_DB = _live_db()
PORT = 8766

LEDGER_TABLES = ("securities", "operations", "holdings", "holdings_history", "account_snapshots", "watchlist", "stances",
                 "premises", "premise_checks", "commodity_links", "risk_contracts")
SYNC_DIRS = ("portfolio", "config", "derived", "watchlist", "experience")
INIT_DIRS = SYNC_DIRS + ("announcements", "research")
INIT_TOP = ("profiles", "cache")   # 抓取缓存与资料档案：只在 init 时复制一次，之后影子自己刷新

sys.path.insert(0, os.path.join(ROOT, "src"))


def _ts():
    return dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _copytree(src, dst, ignore=None):
    if os.path.isdir(src):
        shutil.copytree(src, dst, dirs_exist_ok=True, ignore=ignore)
        return True
    return False


def init() -> int:
    if os.path.realpath(ROOT) == os.path.realpath(LIVE):
        sys.exit("shadow.py 必须在 worktree 里运行，不能在线上目录")
    os.makedirs(os.path.dirname(SHADOW_DB), exist_ok=True)
    if not os.path.exists(CFG):
        cfg = {"_comment": "影子后台配置（P4）：mode=shadow 只记录不通知；库、数据包、业务日志、技术日志都在 worktree 的 data/shadow/ 下（不与线上 ~/logs/fate-wheel 混写）",
               "mode": "shadow", "db_path": "data/shadow/fw.db", "log_dir": "data/shadow/logs",
               "daily_dir": "data/shadow/daily", "shadow_dir": "data/shadow",
               "web": {"host": "127.0.0.1", "port": PORT}, "daemon": {"threads": 6, "lookback_hours": 24, "poll_seconds": 1.0}}
        live_cfg = json.load(open(os.path.join(LIVE, "config", "system.json"), encoding="utf-8"))
        for k in ("decide_not_before", "research", "backup_keep_days"):
            if k in live_cfg:
                cfg[k] = live_cfg[k]
        json.dump(cfg, open(CFG, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
        print(f"写入 {CFG}")
    if not os.path.exists(SHADOW_DB):
        src = sqlite3.connect(f"file:{LIVE_DB}?mode=ro", uri=True)
        dst = sqlite3.connect(SHADOW_DB)
        with dst:
            src.backup(dst)
        src.close()
        # 线上的运行记录只作历史；进行中的标为线上，避免影子启动恢复时误判
        dst.execute("UPDATE job_runs SET status='live-' || status WHERE status='running'")
        # 分界：此前的运行 / 决策 / 通知都是从线上复制来的历史，compare 只看之后影子自己产生的
        dst.execute("INSERT OR REPLACE INTO meta(key, value, updated_at) VALUES ('shadow.started_at', ?, ?)",
                    (dt.datetime.now().astimezone().isoformat(timespec="seconds"),) * 2)
        dst.commit()
        dst.close()
        print(f"影子库 ← 线上库在线备份：{SHADOW_DB}")
    else:
        print(f"影子库已存在，不覆盖：{SHADOW_DB}")
    for d in INIT_DIRS:
        if _copytree(os.path.join(LIVE, "data", d), os.path.join(ROOT, "data", d)):
            print(f"复制 data/{d}")
    for d in INIT_TOP:
        if _copytree(os.path.join(LIVE, d), os.path.join(ROOT, d), ignore=shutil.ignore_patterns("fw_test", "*.py", "*.sh", "prefect_poc")):
            print(f"复制 {d}/")
    notify = os.path.join(ROOT, "config", "notify.json")
    if not os.path.exists(notify):
        shutil.copy(os.path.join(ROOT, "config", "notify.example.json"), notify)
    return sync()


def sync() -> int:
    """台账表整表替换（一个事务内，影子后台读到的要么全旧要么全新）+ 人维护的文件目录覆盖复制。"""
    conn = sqlite3.connect(f"file:{SHADOW_DB}", uri=True, timeout=30)
    conn.execute("PRAGMA busy_timeout=30000")
    conn.execute(f"ATTACH DATABASE 'file:{LIVE_DB}?mode=ro' AS live")
    counts = {}
    with conn:
        for t in LEDGER_TABLES:
            cols = [r[1] for r in conn.execute(f"PRAGMA live.table_info({t})")]
            mine = {r[1] for r in conn.execute(f"PRAGMA main.table_info({t})")}
            cols = [c for c in cols if c in mine]
            if not cols:
                continue
            cl = ",".join(cols)
            conn.execute(f"DELETE FROM main.{t}")
            conn.execute(f"INSERT INTO main.{t}({cl}) SELECT {cl} FROM live.{t}")
            counts[t] = conn.execute(f"SELECT COUNT(*) FROM main.{t}").fetchone()[0]
    conn.execute("DETACH DATABASE live")
    conn.close()
    for d in SYNC_DIRS:
        _copytree(os.path.join(LIVE, "data", d), os.path.join(ROOT, "data", d))
    for f in ("holidays.json", "guards.json", "llm.json"):
        a, b = os.path.join(LIVE, "config", f), os.path.join(ROOT, "config", f)
        if os.path.exists(a) and open(a, "rb").read() != open(b, "rb").read():
            print(f"⚠ config/{f} 与线上不同（影子用分支里的版本，没有覆盖）")
    print(f"{_ts()} sync 完成：{counts}")
    return 0


# ---------------------------------------------------------------- 对比

def _rows(db, sql, args=()):
    c = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    c.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in c.execute(sql, args)]
    finally:
        c.close()


def _t(s):
    return dt.datetime.fromisoformat(s) if s else None


def compare(d: str | None = None) -> int:
    d = d or dt.date.today().isoformat()
    since = (_rows(SHADOW_DB, "SELECT value FROM meta WHERE key='shadow.started_at'") or [{"value": ""}])[0]["value"]
    q_runs = "SELECT * FROM job_runs WHERE trade_date=? ORDER BY scheduled_at, started_at"
    live_runs = [r for r in _rows(LIVE_DB, q_runs, (d,)) if (r["scheduled_at"] or r["started_at"] or "") >= since]
    sh_runs = [r for r in _rows(SHADOW_DB, q_runs, (d,)) if (r["started_at"] or "") >= since]
    L = [f"# 影子对比 {d}", "", f"生成于 {_ts()}；线上 {LIVE_DB}；影子 {SHADOW_DB}；影子起点 {since}（之前的影子库记录是线上历史，不计）", ""]
    problems = []

    def key(r):
        return (r["flow"], (r["scheduled_at"] or "")[11:16])

    def summarize(runs):
        out = {}
        for r in runs:
            out.setdefault(key(r), []).append(r)
        return out
    lv, sv = summarize(live_runs), summarize(sh_runs)
    L += ["## 运行", "", "| 作业 | 计划 | 线上 | 影子 | 影子开始偏差 | 影子步骤未完成 |", "|---|---|---|---|---|---|"]
    for k in sorted(set(lv) | set(sv)):
        lr, sr = lv.get(k, []), sv.get(k, [])
        ls = "、".join(r["status"] for r in lr) or "—"
        ss = "、".join(f"{r['status']}({r.get('trigger') or ''})" for r in sr) or "—"
        lag, bad = "", ""
        if sr:
            r = sr[-1]
            if r.get("trigger") == "cron" and r["scheduled_at"] and r["started_at"]:
                sec = (_t(r["started_at"]) - _t(r["scheduled_at"])).total_seconds()
                lag = f"{sec:.0f}s"
                if sec > 60:
                    problems.append(f"{k[0]} {k[1]} 开始偏差 {sec:.0f}s > 60s")
            steps = _rows(SHADOW_DB, "SELECT step, attempt, status, error FROM job_steps WHERE run_id=? AND status NOT IN "
                                     "('completed','running')", (r["run_id"],))
            bad = "；".join(f"{s['step']}#{s['attempt']} {s['status']}" for s in steps)
        executed = [r for r in sr if r["status"] not in ("skipped",)]
        if len(executed) > 1:
            problems.append(f"{k[0]} {k[1]} 影子重复执行 {len(executed)} 次")
        if lr and not sr and any(r["status"] == "completed" for r in lr):
            problems.append(f"{k[0]} {k[1]} 线上完成、影子没有运行记录（漏跑）")
        if sr and lr and any(r["status"] == "completed" for r in lr) and not any(r["status"] == "completed" for r in sr):
            problems.append(f"{k[0]} {k[1]} 线上完成、影子 {ss}")
        L.append(f"| {k[0]} | {k[1]} | {ls} | {ss} | {lag} | {bad} |")

    q_dec = ("SELECT d.id, d.task, d.slot, d.status, COUNT(a.id) n, "
             "SUM(a.validation='rejected') rej, GROUP_CONCAT(a.code || ':' || a.action, ' ') acts "
             "FROM decisions d LEFT JOIN advices a ON a.decision_id=d.id WHERE d.trade_date=? GROUP BY d.id ORDER BY d.created_at")
    ld = {r["id"]: r for r in _rows(LIVE_DB, q_dec.replace("WHERE d.trade_date=?", "WHERE d.trade_date=? AND d.created_at>=?"), (d, since))}
    sd = {r["id"]: r for r in _rows(SHADOW_DB, q_dec.replace("WHERE d.trade_date=?", "WHERE d.trade_date=? AND d.created_at>=?"), (d, since))}
    L += ["", "## 决策（模型输出本身不要求一致，看是否都产生、校验是否都通过）", "",
          "| 决策 | 线上 状态/建议/拒绝 | 影子 状态/建议/拒绝 | 影子动作 |", "|---|---|---|---|"]
    for k in sorted(set(ld) | set(sd)):
        a, b = ld.get(k), sd.get(k)
        fa = f"{a['status']}/{a['n']}/{a['rej'] or 0}" if a else "—"
        fb = f"{b['status']}/{b['n']}/{b['rej'] or 0}" if b else "—"
        if a and not b:
            problems.append(f"决策 {k} 线上有、影子没有")
        L.append(f"| {k} | {fa} | {fb} | {(b or {}).get('acts') or ''} |")

    q_n = ("SELECT kind, dedup_key, status, sent_at FROM notifications WHERE substr(sent_at,1,10)=? ORDER BY id")
    ln = [n for n in _rows(LIVE_DB, q_n, (d,)) if (n["sent_at"] or "") >= since]
    sn = [n for n in _rows(SHADOW_DB, q_n, (d,)) if (n["sent_at"] or "") >= since]
    dup = {k for k in [n["dedup_key"] for n in sn] if [n["dedup_key"] for n in sn].count(k) > 1}
    if dup:
        problems.append(f"影子通知 dedup_key 重复：{sorted(dup)[:5]}")
    sys_alerts = [n for n in sn if "【系统】" in (n["kind"] or "") or (n["dedup_key"] or "").startswith(("flowfail-", "watchdog-"))]
    L += ["", "## 通知", "", f"- 线上 {len(ln)} 条：{_count(ln)}", f"- 影子 {len(sn)} 条（只记录）：{_count(sn)}",
          f"- 影子系统告警：{', '.join(n['dedup_key'] for n in sys_alerts) or '无'}"]
    if any(n["status"] not in ("shadow", "skipped") for n in sn):
        problems.append("影子出现了非 shadow 状态的通知（可能真的发出去了）")

    L += ["", "## 结论", ""] + ([f"- ❌ {p}" for p in problems] or ["- ✅ 无漏跑、无重复执行、无重复通知，定时偏差 ≤ 60s"])
    text = "\n".join(L) + "\n"
    out = os.path.join(ROOT, "data", "shadow", "compare", f"{d}.md")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    open(out, "w", encoding="utf-8").write(text)
    print(text)
    print(f"已写入 {out}")
    return 1 if problems else 0


def _count(rows):
    c = {}
    for r in rows:
        c[r["kind"]] = c.get(r["kind"], 0) + 1
    return "、".join(f"{k}×{v}" for k, v in c.items()) or "无"


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "init":
        sys.exit(init())
    if cmd == "sync":
        sys.exit(sync())
    if cmd == "compare":
        sys.exit(compare(sys.argv[2] if len(sys.argv) > 2 else None))
    print(__doc__)
    sys.exit(2)
