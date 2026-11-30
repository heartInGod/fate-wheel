"""服务启停与控制台：`fw start | stop | view`。

  start          启动 Prefect server + worker + 控制台网页服务（systemd 系统服务）；已经在运行就重启，并等 server 健康检查通过
  stop           关闭服务（网页 → worker → server）
  view [--no-refresh]
                 打开控制台：网页服务在运行就打开 http://localhost:<端口>/web/console.html（可改配置、触发 flow、重启服务），
                 否则直接打开 web/console.html（只读）。默认先用本地缓存刷新控制台数据，不联网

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

SERVER, WORKER, WEB = "fw-prefect-server", "fw-prefect-worker", "fw-web"
HEALTH_URL = "http://127.0.0.1:4200/api/health"
UI_URL = "http://127.0.0.1:4200"
CONSOLE_HTML = os.path.join(C.ROOT, "web", "console.html")


def _systemctl(*args) -> int:
    cmd = ["systemctl", *args]
    if os.geteuid() != 0:
        cmd = ["sudo", "-n", *cmd]
    return subprocess.run(cmd).returncode


def is_active(unit: str) -> bool:
    r = subprocess.run(["systemctl", "is-active", unit], capture_output=True, text=True)
    return r.stdout.strip() == "active"


def installed(unit: str) -> bool:
    r = subprocess.run(["systemctl", "cat", unit], capture_output=True, text=True)
    return r.returncode == 0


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
    web = f"｜网页 {'运行中' if is_active(WEB) else '未运行'}" if installed(WEB) else "｜网页 未安装"
    return (f"server {'运行中' if is_active(SERVER) else '未运行'}（健康检查 {'通过' if server_healthy() else '未通过'}）"
            f"｜worker {'运行中' if is_active(WORKER) else '未运行'}{web}")


def restart_backend() -> int:
    """（重）启动 Prefect server → 等健康检查 → worker。不碰网页服务（网页上的「重启服务」走这里，避免把自己停掉）。"""
    verb = "restart" if (is_active(SERVER) or is_active(WORKER)) else "start"
    if _systemctl(verb, SERVER) != 0:
        print(f"{SERVER} {verb} 失败，看 journalctl -u {SERVER} -n 50", file=sys.stderr)
        return 1
    if not _wait(server_healthy, 90):
        print(f"server 90 秒内没有通过健康检查（{HEALTH_URL}），看 journalctl -u {SERVER} -n 50", file=sys.stderr)
        return 1
    if _systemctl(verb, WORKER) != 0:
        print(f"{WORKER} {verb} 失败，看 journalctl -u {WORKER} -n 50", file=sys.stderr)
        return 1
    return 0 if _wait(lambda: is_active(WORKER), 30) else 1


def start() -> int:
    was = is_active(SERVER) or is_active(WORKER)
    if was:
        _warn_running("重启")
    print(f"{'重启' if was else '启动'}服务：{SERVER} → {WORKER} → {WEB}")
    rc = restart_backend()
    if rc == 0 and installed(WEB):
        if _systemctl("restart" if is_active(WEB) else "start", WEB) != 0 or not _wait(lambda: is_active(WEB), 15):
            print(f"{WEB} 启动失败，看 journalctl -u {WEB} -n 50", file=sys.stderr)
            rc = 1
    elif rc == 0:
        print(f"{WEB} 未安装：运行 bash setup/install.sh --systemd 安装后才能在网页上改配置", file=sys.stderr)
    print(status_line())
    if rc == 0:
        from fw import webapp
        print(f"控制台：{webapp.url()}；Prefect 界面：{UI_URL}")
    return rc


def stop() -> int:
    units = [u for u in (WEB, WORKER, SERVER) if is_active(u)]
    if not units:
        print("服务没有在运行。")
        return 0
    _warn_running("停止")
    rc = 0
    for u in units:
        rc = rc or _systemctl("stop", u)
    print(status_line())
    return rc


def _open(target: str) -> bool:
    """WSL 里用 Windows 默认浏览器打开（网址或本地文件）；其余环境用 xdg-open。"""
    if shutil.which("wslview"):
        return subprocess.run(["wslview", target]).returncode == 0
    if shutil.which("explorer.exe"):
        if not target.startswith("http"):
            target = subprocess.run(["wslpath", "-w", target], capture_output=True, text=True).stdout.strip()
        subprocess.run(["explorer.exe", target])   # explorer.exe 成功时也常返回 1，不以返回码判断
        return True
    if shutil.which("xdg-open"):
        return subprocess.run(["xdg-open", target]).returncode == 0
    return False


def view(refresh=True) -> int:
    if refresh:
        print("刷新控制台数据（本地缓存，不联网）…")
        r = subprocess.run([sys.executable, os.path.join(C.ROOT, "main.py"), "console"], cwd=C.ROOT,
                           capture_output=True, text=True, timeout=300)
        if r.returncode != 0:
            print(f"控制台数据刷新失败（rc={r.returncode}），打开上次生成的数据：{(r.stderr or r.stdout).strip()[-300:]}",
                  file=sys.stderr)
    if is_active(WEB):
        from fw import webapp
        target = webapp.url()
    else:
        target = CONSOLE_HTML
        print("网页服务没有运行，打开只读页面（改配置 / 触发 flow 需要先 fw start）")
    if target == CONSOLE_HTML and not os.path.exists(CONSOLE_HTML):
        print(f"找不到 {CONSOLE_HTML}", file=sys.stderr)
        return 1
    if not _open(target):
        print(f"没有可用的打开方式，请手动打开：{target}")
        return 1
    print(f"已打开控制台：{target if target.startswith('http') else C.relpath(target)}")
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
