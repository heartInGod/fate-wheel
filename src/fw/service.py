"""服务启停与控制台：`fate-wheel start | stop | view`（等价于 `fw start | stop | view`）。

  start          启动 Prefect server + worker（systemd 系统服务）；已经在运行就重启，然后等 server 健康检查通过
  stop           关闭服务（先停 worker，再停 server）
  view [--no-refresh]
                 打开控制台 web/console.html（默认先用本地缓存刷新控制台数据，不联网）

服务单元见 setup/systemd/，由 setup/install.sh --systemd 安装；启停需要 sudo。
重启 / 停止 worker 会中断正在运行的 flow（盘中时点被中断后要用 fw ctl run intraday --slot HH:MM --force 补跑）。
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
import urllib.request

from fw import common as C

SERVER, WORKER = "fw-prefect-server", "fw-prefect-worker"
HEALTH_URL = "http://127.0.0.1:4200/api/health"
UI_URL = "http://127.0.0.1:4200"
CONSOLE_HTML = os.path.join(C.ROOT, "web", "console.html")


def _systemctl(*args) -> int:
    cmd = ["systemctl", *args]
    if os.geteuid() != 0:
        cmd = ["sudo", *cmd]
    return subprocess.run(cmd).returncode


def is_active(unit: str) -> bool:
    r = subprocess.run(["systemctl", "is-active", unit], capture_output=True, text=True)
    return r.stdout.strip() == "active"


def server_healthy(timeout=3) -> bool:
    try:
        with urllib.request.urlopen(HEALTH_URL, timeout=timeout) as r:
            return r.status == 200
    except Exception:  # noqa: BLE001
        return False


def _wait(pred, seconds: int) -> bool:
    end = time.time() + seconds
    while time.time() < end:
        if pred():
            return True
        time.sleep(1)
    return pred()


def running_flows() -> list[str]:
    """今天还在运行的 flow（job_runs.status=running），重启 / 停止前提示会被中断。"""
    try:
        from fw.store import db
        with db.session() as conn:
            rows = conn.execute("SELECT flow, scheduled_at FROM job_runs WHERE status='running' AND trade_date=?",
                                (C.today_str(),)).fetchall()
        return [f"{r[0]}（计划 {str(r[1])[11:16]}）" for r in rows]
    except Exception:  # noqa: BLE001
        return []


def _warn_running(verb: str):
    busy = running_flows()
    if busy:
        print(f"注意：{verb}会中断正在运行的 flow：{'、'.join(busy)}")


def status_line() -> str:
    return (f"server {'运行中' if is_active(SERVER) else '未运行'}（健康检查 {'通过' if server_healthy() else '未通过'}）"
            f"｜worker {'运行中' if is_active(WORKER) else '未运行'}")


def start() -> int:
    was = is_active(SERVER) or is_active(WORKER)
    if was:
        _warn_running("重启")
    verb = "restart" if was else "start"
    print(f"{'重启' if was else '启动'}服务：{SERVER} → {WORKER}")
    if _systemctl(verb, SERVER) != 0:
        print(f"{SERVER} {verb} 失败，看 journalctl -u {SERVER} -n 50", file=sys.stderr)
        return 1
    if not _wait(server_healthy, 90):
        print(f"server 90 秒内没有通过健康检查（{HEALTH_URL}），看 journalctl -u {SERVER} -n 50", file=sys.stderr)
        return 1
    if _systemctl(verb, WORKER) != 0:
        print(f"{WORKER} {verb} 失败，看 journalctl -u {WORKER} -n 50", file=sys.stderr)
        return 1
    ok = _wait(lambda: is_active(WORKER), 30)
    print(status_line())
    print(f"Prefect 界面：{UI_URL}；今天的运行：fw ctl status")
    return 0 if ok else 1


def stop() -> int:
    if not (is_active(SERVER) or is_active(WORKER)):
        print("服务没有在运行。")
        return 0
    _warn_running("停止")
    rc = _systemctl("stop", WORKER) or _systemctl("stop", SERVER)
    print(status_line())
    return rc


def _open(path: str) -> bool:
    """WSL 里用 Windows 默认浏览器打开；其余环境用 xdg-open。"""
    if shutil.which("wslview"):
        return subprocess.run(["wslview", path]).returncode == 0
    if shutil.which("explorer.exe"):
        win = subprocess.run(["wslpath", "-w", path], capture_output=True, text=True).stdout.strip()
        subprocess.run(["explorer.exe", win])   # explorer.exe 成功时也常返回 1，不以返回码判断
        return True
    if shutil.which("xdg-open"):
        return subprocess.run(["xdg-open", path]).returncode == 0
    return False


def view(refresh=True) -> int:
    if refresh:
        print("刷新控制台数据（本地缓存，不联网）…")
        r = subprocess.run([sys.executable, os.path.join(C.ROOT, "main.py"), "console"], cwd=C.ROOT,
                           capture_output=True, text=True, timeout=300)
        if r.returncode != 0:
            print(f"控制台数据刷新失败（rc={r.returncode}），打开上次生成的数据：{(r.stderr or r.stdout).strip()[-300:]}",
                  file=sys.stderr)
    if not os.path.exists(CONSOLE_HTML):
        print(f"找不到 {CONSOLE_HTML}", file=sys.stderr)
        return 1
    if not _open(CONSOLE_HTML):
        print(f"没有可用的打开方式，请手动打开：{CONSOLE_HTML}")
        return 1
    print(f"已打开控制台：{C.relpath(CONSOLE_HTML)}")
    return 0


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    cmd, rest = (argv[0], argv[1:]) if argv else ("", [])
    if cmd == "start":
        return start()
    if cmd == "stop":
        return stop()
    if cmd == "view":
        return view(refresh="--no-refresh" not in rest)
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main())
