#!/usr/bin/env python3
"""feat/external-data-dirs：把 fw.db 与技术日志的默认位置移到家目录。先全部校验再写，任何一处不匹配就整体中止。"""
import os
import sys

WT = os.path.expanduser("~/projects/fate-wheel-ddirs")

EDITS = {
    "src/fw/common.py": [
        ("# 项目根：src/fw/common.py 上溯三级。data/、logs/、cache/、config/ 都相对它",
         "# 项目根：src/fw/common.py 上溯三级。data/、cache/、config/ 都相对它；库与技术日志默认在家目录（见 db_path / log_dir）"),
        ('    "db_path": "data/fw.db",\n',
         '    # 数据层与项目解耦：库和技术日志默认放在家目录，切分支 / 换 worktree 不影响；相对路径仍相对 ROOT（影子 / 测试配置用）\n'
         '    "db_path": "~/db/fate-wheel/fw.db",\n'
         '    "log_dir": "~/logs/fate-wheel",\n'),
    ],
    "config/system.json": [
        ("台账（持仓 / 账户 / 成交 / 自选股）在 db_path 指向的 SQLite（唯一真源）。",
         "台账（持仓 / 账户 / 成交 / 自选股）在 db_path 指向的 SQLite（唯一真源）；系统运行日志在 log_dir 下按日期分目录。"
         "两者默认在家目录（~/db/fate-wheel、~/logs/fate-wheel），与项目目录解耦，切分支 / 换 worktree 不影响；改动需 fw start 重启后台。"),
        ('  "db_path": "data/fw.db",\n',
         '  "db_path": "~/db/fate-wheel/fw.db",\n  "log_dir": "~/logs/fate-wheel",\n'),
    ],
    "src/fw/util/logroll.py": [
        ("本模块只写 logs/YYYY-MM-DD/，",
         "本模块只写 <log_dir>/YYYY-MM-DD/（config/system.json 的 log_dir，默认 ~/logs/fate-wheel），"),
        ("  * ROOT 来自 fw.common；", "  * 日志根目录来自 config/system.json 的 log_dir（与项目目录解耦）；"),
        ("开启 logs/<日期>/ops.log；所有 logger 同时写文件", "开启 <log_dir>/<日期>/ops.log；所有 logger 同时写文件"),
        ('from fw.common import ROOT\n\nSYS_LOGS = Path(ROOT) / "logs"\n',
         'from fw import common as C\n\n'
         '# 改 log_dir 需重启后台；测试直接替换本变量指向临时目录\n'
         'SYS_LOGS = Path(C.abspath(C.system_config()["log_dir"]))\n'),
        ('"""删除 logs/ 下早于', '"""删除 SYS_LOGS 下早于'),
        ('"""logging handler：写 logs/<当天>/<name>', '"""logging handler：写 <log_dir>/<当天>/<name>'),
        ('"""开启 logs/<日期>/<name>：', '"""开启 <log_dir>/<日期>/<name>：'),
    ],
    "src/fw/agent/tasks.py": [
        ('    return os.path.join(C.ROOT, "logs", C.norm_date(trade_date), "llm", f"{run_id}{suffix}.json")\n',
         '    from fw.util import logroll\n'
         '    return os.path.join(logroll.SYS_LOGS, C.norm_date(trade_date), "llm", f"{run_id}{suffix}.json")\n'),
    ],
    "src/fw/agent/research.py": [
        ('    diag = os.path.join(C.ROOT, "logs", C.norm_date(trade_date), "research",',
         '    from fw.util import logroll\n'
         '    diag = os.path.join(logroll.SYS_LOGS, C.norm_date(trade_date), "research",'),
    ],
    "src/fw/llm/loop.py": [
        ("transcript 逐步写 logs/<日>/llm/<run_id>.json", "transcript 逐步写 <log_dir>/<日>/llm/<run_id>.json"),
    ],
    "main.py": [
        ('"""查询系统运行日志 logs/YYYY-MM-DD/ops.log', '"""查询系统运行日志 <log_dir>/YYYY-MM-DD/ops.log'),
        ('        print("暂无系统日志（logs/*/ops.log）。运行任意命令后自动生成。")',
         '        print(f"暂无系统日志（{logroll.SYS_LOGS}/*/ops.log）。运行任意命令后自动生成。")'),
        ("台账在 data/fw.db（SQLite，唯一真源）", "台账在 ~/db/fate-wheel/fw.db（SQLite，唯一真源）"),
    ],
    "src/fw/store/db.py": [
        ('"""SQLite 连接与迁移（data/fw.db，WAL）。', '"""SQLite 连接与迁移（默认 ~/db/fate-wheel/fw.db，WAL）。'),
    ],
    "src/fw/webapp.py": [
        ("每次修改写系统运行日志（logs/<日>/ops.log，logger=config）", "每次修改写系统运行日志（<log_dir>/<日>/ops.log，logger=config）"),
    ],
    "src/fw/__init__.py": [
        ("与系统数据（data/fw.db）", "与系统数据（~/db/fate-wheel/fw.db）"),
    ],
    "src/fw/util/datamul.py": [
        ("  data/fw.db        SQLite：", "  ~/db/fate-wheel/fw.db  SQLite："),
    ],
    "src/fw/console.py": [
        ("数据来源：data/fw.db（持仓", "数据来源：fw.db（db_path，持仓"),
    ],
    "setup/shadow.py": [
        ('LIVE_DB = os.path.join(LIVE, "data", "fw.db")\n',
         '\n\ndef _live_db() -> str:\n'
         '    """线上库位置：读线上 config/system.json 的 db_path（~ 展开；相对路径相对线上目录）。"""\n'
         '    try:\n'
         '        p = json.load(open(os.path.join(LIVE, "config", "system.json"), encoding="utf-8")).get("db_path")\n'
         '    except OSError:\n'
         '        p = None\n'
         '    p = os.path.expanduser(p or "~/db/fate-wheel/fw.db")\n'
         '    return p if os.path.isabs(p) else os.path.join(LIVE, p)\n\n\n'
         'LIVE_DB = _live_db()\n'),
        ('"mode": "shadow", "db_path": "data/shadow/fw.db", "daily_dir": "data/shadow/daily", "shadow_dir": "data/shadow",',
         '"mode": "shadow", "db_path": "data/shadow/fw.db", "log_dir": "data/shadow/logs",\n'
         '               "daily_dir": "data/shadow/daily", "shadow_dir": "data/shadow",'),
        ("库、数据包、业务日志都在 worktree 的 data/shadow/ 下", "库、数据包、业务日志、技术日志都在 worktree 的 data/shadow/ 下（不与线上 ~/logs/fate-wheel 混写）"),
    ],
    "setup/validate_flows.sh": [
        ('"db_path": "cache/fw_test/fw.db"}', '"db_path": "cache/fw_test/fw.db", "log_dir": "cache/fw_test/logs"}'),
    ],
    "src/tests/fw_testbase.py": [
        ('"shadow_dir": os.path.join(self.tmp, "shadow"), "db_path": os.path.join(self.tmp, "fw.db")}',
         '"shadow_dir": os.path.join(self.tmp, "shadow"), "db_path": os.path.join(self.tmp, "fw.db"),\n'
         '               "log_dir": os.path.join(self.tmp, "logs")}'),
    ],
    ".gitignore": [
        ("# ---- 技术侧运行日志（耗时/阶段/异常，logs/YYYY-MM-DD/ops.log）----",
         "# ---- 技术侧运行日志旧位置（现在默认在 ~/logs/fate-wheel/，fw.db 在 ~/db/fate-wheel/，均不在项目内）----"),
    ],
    "AGENTS.md": [
        ("  运行状态全部在 `data/fw.db`（", "  运行状态全部在 `~/db/fate-wheel/fw.db`（"),
        ("- 台账（持仓、账户、成交、自选股）唯一真源是 `data/fw.db`（SQLite）",
         "- 数据层与项目解耦：库在 `~/db/fate-wheel/fw.db`（`config/system.json` 的 `db_path`），技术日志在 `~/logs/fate-wheel/<YYYY-MM-DD>/`（`log_dir`），"
         "切分支、换 worktree 不影响；不要在项目里再建 `logs/` 或 `data/fw.db`。\n"
         "- 台账（持仓、账户、成交、自选股）唯一真源是 `fw.db`（SQLite）"),
    ],
    "setup/README.md": [
        ("| `db_path` | `data/fw.db` | SQLite 主库：",
         "| `db_path` | `~/db/fate-wheel/fw.db` | SQLite 主库（与项目目录解耦，切分支 / 换 worktree 不影响）："),
        ("迁移到新机器只需拷贝这个文件（建议先 `fw store backup` 取一致快照） |\n",
         "迁移到新机器只需拷贝这个文件（建议先 `fw store backup` 取一致快照） |\n"
         "| `log_dir` | `~/logs/fate-wheel` | 系统运行日志根目录，下面直接是 `<YYYY-MM-DD>/`（`ops.log`、`sched.log`、`llm/`、`research/`），保留 90 天（`FW_LOG_KEEP_DAYS`） |\n"),
        ("`mode` 等改动下次运行生效；`web` / `daemon` 改动需 `fw start` 重启后台。",
         "`mode` 等改动下次运行生效；`web` / `daemon` / `db_path` / `log_dir` 改动需 `fw start` 重启后台（换库位置要先停后台再搬文件，见 `setup/migrate_data_dirs.sh`）。"),
        ("调度说明 `logs/<日>/sched.log`", "调度说明 `~/logs/fate-wheel/<日>/sched.log`"),
    ],
    "docs/data_sources.md": [
        ("| `data/fw.db` | SQLite：", "| `~/db/fate-wheel/fw.db` | SQLite："),
        ("迁移到新机器只需拷贝 `data/fw.db`", "迁移到新机器只需拷贝 `~/db/fate-wheel/fw.db`"),
        ("技术运行日志在 `logs/`；", "技术运行日志在 `~/logs/fate-wheel/`（库与日志都与项目目录解耦）；"),
        ("系统运行日志独立放在 **`logs/YYYY-MM-DD/ops.log`**", "系统运行日志独立放在 **`~/logs/fate-wheel/YYYY-MM-DD/ops.log`**（`config/system.json` 的 `log_dir`）"),
    ],
    "README.md": [
        ("存储：SQLite data/fw.db + 文件", "存储：SQLite ~/db/fate-wheel/fw.db + 文件"),
    ],
}


def main():
    staged = {}
    bad = []
    for rel, pairs in EDITS.items():
        p = os.path.join(WT, rel)
        text = open(p, encoding="utf-8", newline="").read()
        for old, new in pairs:
            n = text.count(old)
            if n != 1:
                bad.append(f"{rel}: 期望 1 处，实际 {n} 处：{old[:60]!r}")
                continue
            text = text.replace(old, new)
        staged[p] = text
    if bad:
        print("中止，未写任何文件：\n" + "\n".join(bad))
        return 1
    for p, text in staged.items():
        with open(p, "w", encoding="utf-8", newline="") as f:
            f.write(text)
    print(f"已修改 {len(staged)} 个文件")
    return 0


if __name__ == "__main__":
    sys.exit(main())
