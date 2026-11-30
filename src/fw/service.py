"""服务启停与控制台：`fw start | stop | view`。

  start          启动后台 fw-daemon（systemd 系统服务：调度 + 作业执行 + 控制台网页，一个进程）；已在运行就重启，
                 并等 http://127.0.0.1:<端口>/api/health 通过
  stop           关闭后台
  view           打开控制台 http://localhost:<端口>/web/console.html（数据由后台按请求实时读取；需要后台在运行）

服务单元见 setup/systemd/fw-daemon.service，由 setup/install.sh --systemd 安装；启停需要 sudo。
重启 / 停止会中断正在运行的作业：下次启动时自动标记为崩溃，并在截止时间内补跑最近一个时点（盘前只补跑决策阶段）。
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request

DAEMON = "fw-daemon"


def health_url() -> str:
    from fw import webapp
    return f"http://127.0.0.1:{webapp.web_cfg()['port']}/api/health"


def _systemctl(*args) -> int:
    cmd = ["systemctl", *args]
    if os.geteuid() != 0:
        cmd = ["sudo", "-n", *cmd]
    return subprocess.run(cmd).returncode


def is_active(unit: str = DAEMON) -> bool:
    r = subprocess.run(["systemctl", "is-active", unit], capture_output=True, text=True)
    return r.stdout.strip() == "active"


def installed(unit: str = DAEMON) -> bool:
    r = subprocess.run(["systemctl", "cat", unit], capture_output=True, text=True)
    return r.returncode == 0


def health(timeout=3) -> dict | None:
    """后台健康检查结果；连不上返回 None（前台 fw web 运行时同样能查到）。"""
    try:
        with urllib.request.urlopen(health_url(), timeout=timeout) as r:
            return json.loads(r.read()) if r.status == 200 else None
    except Exception:  # noqa: BLE001
        return None


def _wait(pred, seconds: int) -> bool:
    end = time.time() + seconds
    while time.time() < end:
        if pred():
            return True
        time.sleep(1)
    return pred()


def running_flows() -> list[str]:
    """还在运行的作业（job_runs.status=running），重启 / 停止前提示会被中断。"""
    try:
        from fw.store import db
        with db.session() as conn:
            rows = conn.execute("SELECT flow, scheduled_at FROM job_runs WHERE status='running'").fetchall()
        return [f"{r[0]}（计划 {str(r[1])[5:16].replace('T', ' ')}）" for r in rows]
    except Exception:  # noqa: BLE001
        return []


def _warn_running(verb: str):
    busy = running_flows()
    if busy:
        print(f"注意：{verb}会中断正在运行的作业：{'、'.join(busy)}（下次启动标记为崩溃，截止时间内自动补跑）")


def status_line() -> str:
    h = health()
    unit = ("运行中" if is_active() else "未运行") if installed() else "未安装"
    hs = f"通过（pid {h.get('pid')}）" if h else "未通过"
    return f"{DAEMON} {unit}｜健康检查 {hs}" + ("｜调度器未运行" if h and not h.get("scheduler") else "")


def start() -> int:
    if not installed():
        print(f"{DAEMON} 未安装：运行 bash setup/install.sh --systemd（排障可前台运行 fw web）", file=sys.stderr)
        return 1
    was = is_active()
    if was:
        _warn_running("重启")
    verb = "restart" if was else "start"
    print(f"{'重启' if was else '启动'}后台：{DAEMON}")
    if _systemctl(verb, DAEMON) != 0:
        print(f"{DAEMON} {verb} 失败，看 journalctl -u {DAEMON} -n 50", file=sys.stderr)
        return 1
    if not _wait(lambda: health() is not None, 60):
        print(f"60 秒内没有通过健康检查（{health_url()}），看 journalctl -u {DAEMON} -n 50", file=sys.stderr)
        print(status_line())
        return 1
    print(status_line())
    from fw import webapp
    print(f"控制台：{webapp.url()}")
    return 0


def stop() -> int:
    if not is_active():
        print("后台没有在运行。")
        return 0
    _warn_running("停止")
    rc = _systemctl("stop", DAEMON)
    print(status_line())
    return rc


def _open(target: str) -> bool:
    """WSL 里用 Windows 默认浏览器打开网址；其余环境用 xdg-open。"""
    if shutil.which("wslview"):
        return subprocess.run(["wslview", target]).returncode == 0
    if shutil.which("explorer.exe"):
        subprocess.run(["explorer.exe", target])   # explorer.exe 成功时也常返回 1，不以返回码判断
        return True
    if shutil.which("xdg-open"):
        return subprocess.run(["xdg-open", target]).returncode == 0
    return False


def view() -> int:
    if health() is None:
        print(f"后台没有运行（{health_url()} 连不上）：先执行 fw start（控制台数据由它按请求读取）", file=sys.stderr)
        return 1
    from fw import webapp
    target = webapp.url()
    if not _open(target):
        print(f"没有可用的打开方式，请手动打开：{target}")
        return 1
    print(f"已打开控制台：{target}")
    return 0


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    cmd = argv[0] if argv else ""
    if cmd == "start":
        return start()
    if cmd == "stop":
        return stop()
    if cmd == "view":
        return view()
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main())
