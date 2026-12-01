#!/usr/bin/env python3
"""fate-wheel 统一入口：python3 main.py <命令> [参数...]（WSL 里用包装命令 `fw <命令>`）。

服务（单进程后台 fw-daemon：调度 + 作业执行 + 控制台网页，设计见 docs/refactor/single_process_daemon_design.md）：
  fw start                             启动后台（systemd 服务 fw-daemon）；已在运行则重启
  fw stop                              关闭后台
  fw view [--no-refresh]               打开控制台（可改系统配置、触发作业、暂停 / 恢复定时）
  fw web [--port N]                    前台运行后台本体（排障用；不能与 systemd 的 fw-daemon 同时运行）

后台系统（业务设计见 docs/refactor/agent_system_design.md）：
  fw ctl status                        今天跑得怎样（作业运行与步骤、调度与暂停、后台心跳、通知、LLM 用量）
  fw ctl run premarket [--date D] [--force] [--no-llm] [--wait] [--local]
  fw ctl pause|resume <作业>           暂停 / 恢复定时
  fw ctl decisions [--date D]          当天决策与校验结果
  fw monitor once|status|eval|check    实时盯盘排障（采样一次 / 今日事件 / 事后评估 / 校验 config/monitor.json）
  fw step compute --date D             单步排障（overnight/archives/main/compute/gate/context/research/decide/intraday/review）
  fw store status|holding|account|op|reconcile|import|export-csv|backup   台账在 ~/db/fate-wheel/fw.db（SQLite，唯一真源）

台账录入：
  fw record-op 买入 600353 500 19.80   记一笔成交（写 fw.db）
  fw store holding set|rm|list ...     按券商快照维护持仓；fw store account set 总资产 ... 记账户快照
  fw thesis list|check|propose ...     维护持仓定位与前提（thesis.json 只经此命令写）

规则引擎与工具（收盘 flow 也会调用）：
  fw evaluate [--date D] | fw calibrate [show] | fw core review | fw notify --file F

  fw logs [tail N|days N|path]   fw list   fw test
"""
import os
import runpy
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(ROOT, "src")
if SRC not in sys.path:
    sys.path.insert(0, SRC)

# 命令 -> (模块, 说明)
COMMANDS = {
    "start":     ("fw.service", "启动后台 fw-daemon（调度 + 作业 + 控制台网页，一个进程）；已在运行则重启"),
    "stop":      ("fw.service", "关闭后台"),
    "view":      ("fw.service", "打开控制台"),
    "daemon":    ("fw.daemon", "后台本体（systemd 服务 fw-daemon 的入口；前台运行用于排障）"),
    "web":       ("fw.daemon", "同 daemon：前台运行后台本体（控制台 + 调度；只监听 127.0.0.1）"),
    "store":     ("fw.cli", "SQLite 台账：status / holding / account set / op add / reconcile / import / export-csv / backup"),
    "ctl":       ("fw.cli", "运维：status / run <作业> / pause / resume / llm / decisions"),
    "cand":      ("fw.cli", "手工候选名单（总是显示在控制台候选区）：list / add 代码... / rm 代码..."),
    "step":      ("fw.cli", "单步排障：overnight / archives / main / compute / gate / context / research / decide / intraday / review"),
    "record-op": ("fw.tools.record_op", "记一笔实际成交（写 fw.db）"),
    "thesis":    ("fw.tools.thesis_cli", "维护持仓定位与前提（thesis.json）"),
    "evaluate":  ("fw.engine.evaluate", "规则引擎信号的收盘评估"),
    "calibrate": ("fw.engine.calibrate", "动态阈值校准（写 rules_auto.json）"),
    "core":      ("fw.engine.core_value", "长线价值仓：目标价与复查（core review）"),
    "notify":    ("fw.notify", "统一通知出口（飞书 / 微信，见 config/notify.json）"),
    "monitor":   ("fw.monitor", "实时盯盘排障：once [--market] / status / eval / check（阈值在 config/monitor.json）"),
    # 引擎模块自带的命令行（排障 / 人工查看）
    "signals":   ("fw.engine.signals_engine", "规则引擎预览：signals --no-record / --mode premarket"),
    "etf":       ("fw.engine.etf_value", "ETF 指数估值法"),
    "industry":  ("fw.engine.industry_heat", "行业景气分排名"),
    "policy":    ("fw.engine.policy_signal", "政策信号分（policy [日期] / check）"),
    "risk-core": ("fw.engine.risk_core", "长线风险契约与建议台账"),
    "portfolio": ("fw.engine.portfolio_risk", "组合风险情景与预算"),
    "experience": ("fw.util.experience_store", "经验文档路径与 30 天滚动清理"),
    "datamul":   ("fw.util.datamul", "数据文件归档路径解析与校验"),
}
FW_CLI = "fw.cli"
FULL_ARGV = {FW_CLI, "fw.service"}   # 这些模块按第一个参数分派子命令，要收到命令名本身


def show_logs(args):
    """查询系统运行日志 <log_dir>/YYYY-MM-DD/ops.log（技术侧：耗时/阶段/异常）。"""
    import glob
    from fw.util import logroll
    days, tail, i = 90, None, 0
    while i < len(args):
        a = args[i]
        if a == "path":
            print(logroll.latest("ops.log"))
            return 0
        if a == "days" and i + 1 < len(args):
            days = int(args[i + 1]); i += 1
        elif a == "tail" and i + 1 < len(args):
            tail = int(args[i + 1]); i += 1
        elif a.isdigit():
            tail = int(a)
        i += 1
    files = sorted(f for f in glob.glob(os.path.join(logroll.SYS_LOGS, "*", "ops.log")) if os.path.isfile(f))[-days:]
    if not files:
        print(f"暂无系统日志（{logroll.SYS_LOGS}/*/ops.log）。运行任意命令后自动生成。")
        return 0
    if tail is not None:
        files = files[-1:]
    for f in files:
        print(f"=== {f} ===")
        try:
            with open(f, encoding="utf-8") as fh:
                lines = fh.readlines()
            sys.stdout.writelines(lines[-tail:] if tail is not None else lines)
        except OSError as e:
            print(f"读取失败: {e}", file=sys.stderr)
    return 0


def show_help():
    print(__doc__)
    print("可用命令：")
    width = max(len(k) for k in COMMANDS)
    for name, (_, desc) in COMMANDS.items():
        print(f"  {name:<{width}}  {desc}")
    print(f"  {'logs':<{width}}  查询系统运行日志（logs path|tail N|days N）")
    print(f"  {'list':<{width}}  列出全部命令")
    print(f"  {'test':<{width}}  运行全部单元测试")


def run_tests():
    import glob
    import unittest
    suite, loader = unittest.TestSuite(), unittest.TestLoader()
    test_dir = os.path.join(SRC, "tests")
    sys.path.insert(0, test_dir)
    for path in sorted(glob.glob(os.path.join(test_dir, "test_*.py"))):
        name = os.path.splitext(os.path.basename(path))[0]
        try:
            suite.addTests(loader.loadTestsFromName(name))
        except Exception as exc:  # 收集阶段出错也计入失败
            print(f"加载 {name} 失败: {exc}", file=sys.stderr)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    return 0 if result.wasSuccessful() else 1


def _run_logged(cmd, args, fn):
    """执行命令并写系统运行日志：开始/结束/耗时/退出码，异常带 traceback。"""
    import time
    from fw.util import logroll
    logroll.ops_start()
    log = logroll.logger("cmd")
    log.info("BEGIN %s %s", cmd, " ".join(str(a) for a in args[:6]), extra={"file_only": True})
    t0, rc = time.time(), 0
    try:
        result = fn()
        if isinstance(result, int):
            rc = result
    except SystemExit as e:
        rc = e.code if isinstance(e.code, int) else (0 if e.code is None else 1)
        if e.code is not None and not isinstance(e.code, int):
            print(e.code, file=sys.stderr)   # sys.exit("提示") 的文字要让人看到
    except BaseException as e:
        log.error("ERROR %s 未捕获异常: %s: %s", cmd, type(e).__name__, e, exc_info=True, extra={"file_only": True})
        logroll.ops_flush()
        raise
    finally:
        log.info("END %s rc=%s elapsed=%.3fs", cmd, rc, time.time() - t0, extra={"file_only": True})
        logroll.ops_flush()
    return rc


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] in ("-h", "--help", "help", "list"):
        show_help()
        return 0
    cmd = argv[0]
    if cmd == "logs":
        return show_logs(argv[1:])
    if cmd == "test":
        return _run_logged("test", argv[1:], run_tests)
    if cmd not in COMMANDS:
        print(f"未知命令: {cmd}\n", file=sys.stderr)
        show_help()
        return 2
    mod, _ = COMMANDS[cmd]

    def _exec():
        saved = sys.argv
        try:
            # fw.cli / fw.service 共用一个入口：把命令名（store/ctl/… 或 start/stop/view）一并传下去
            sys.argv = [mod] + (argv if mod in FULL_ARGV else argv[1:])
            runpy.run_module(mod, run_name="__main__", alter_sys=True)
            return 0
        finally:
            sys.argv = saved

    return _run_logged(cmd, argv[1:], _exec)


if __name__ == "__main__":
    sys.exit(main())
