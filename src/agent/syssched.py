#!/usr/bin/env python3
"""系统调度入口：确定性任务由操作系统调度器（Windows 任务计划程序）触发，不再依赖某个 agent 产品的定时任务。

  fw sched run <作业>        系统调度器调用：执行一个作业（带锁、落状态，失败不影响其它作业）
  fw sched ensure <作业>     agent 调用：系统已做过且仍有效就复用结果，否则就地执行；标准输出与原命令一致
  fw sched status [yyyyMMdd] 查看某天各作业的状态
  fw sched jobs              列出系统调度定义（setup/scheduler/jobs.json）

作业：
  premarket  盘前快照：fetch snapshot mode=premarket，并归档为 09:00 时点
  snapshot   盘中时点快照：按当前时刻就近匹配计划时点（collect_snapshot），归档到 cache/snapshots/
  close      收盘：evaluate --quiet → calibrate → dashboard
  catchup    日终补漏：catchup.py（只能在当天所有档位与兜底都结束之后跑，
             因为它补写的「## HH:MM … （补跑）」标题会让兜底 agent 误以为主力已完成）

ensure 的语义（agent 一侧只认这一条命令，不关心系统调度有没有跑）：
  premarket / intraday
      抓数全程持同一把锁 fetch.lock：系统采集正在跑就等它（最多 LOCK_WAIT 秒），主力与兜底 agent
      也会互相等待，不会再出现两个进程同时抓同一份快照。
      cache/snapshot_{mode}.json 是今天的且在 max_age 内 → 直接打印；否则就地抓取（并补归档该时点）。
  close
      今天 close=ok 且当天信号文件没在那次运行开始之后再被改过 → 打印那次的输出；
      否则就地重跑（calibrate 今天已成功则只重跑 evaluate 与 dashboard；calibrate 同日重跑本身也不会叠加限幅）。

状态：cache/sched/yyyyMMdd.json；每个作业的完整输出：cache/sched/yyyyMMdd_<作业>.txt；
运行流水：logs/YYYY-MM-DD/sched.log。注意任务计划程序经 conhost --headless 启动时拿不到退出码，
「成没成」以这里的状态文件为准。
"""
import contextlib
import datetime
import fcntl
import json
import os
import subprocess
import sys
import time

from paths import ROOT

MAIN = os.path.join(ROOT, "main.py")
CACHE = os.path.join(ROOT, "cache")
SCHED_DIR = os.path.join(CACHE, "sched")
SIG_DIR = os.path.join(ROOT, "data", "report", "signals")
JOBS_FILE = os.path.join(ROOT, "setup", "scheduler", "jobs.json")

LOCK_WAIT = 480                                    # 抓数最长 440 秒（ops.log 实测），留余量
MAX_AGE = {"intraday": 300, "premarket": 1800}     # 快照多新算「可复用」（秒）
SLOT_OF_MODE = {"premarket": "09:00"}
JOB_TIMEOUT = {"evaluate": 600, "calibrate": 900, "dashboard": 120, "catchup": 900, "fetch": 600}


# ----------------------------------------------------------------- 基础设施
def _now():
    return datetime.datetime.now()


def _today():
    return _now().strftime("%Y%m%d")


def _log(msg):
    """一行流水：同时写 stderr（agent / 手动运行可见）和 logs/当天/sched.log（系统调度下唯一可见处）。"""
    line = f"{_now():%H:%M:%S} {msg}"
    print(f"[sched] {line}", file=sys.stderr)
    try:
        import logroll
        with open(logroll.path("sched.log"), "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:  # noqa: BLE001  日志失败不影响作业
        pass


@contextlib.contextmanager
def lock(name, wait=LOCK_WAIT):
    """进程间互斥（flock）。拿不到就每 2 秒重试，超过 wait 秒抛 TimeoutError。"""
    os.makedirs(SCHED_DIR, exist_ok=True)
    fh = open(os.path.join(SCHED_DIR, f"{name}.lock"), "w")
    t0 = time.time()
    waited = False
    try:
        while True:
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if not waited:
                    _log(f"{name}.lock 被占用（系统采集或另一个任务正在跑），等待…")
                    waited = True
                if time.time() - t0 > wait:
                    raise TimeoutError(f"等待 {name}.lock 超过 {wait} 秒")
                time.sleep(2)
        if waited:
            _log(f"{name}.lock 已获得（等了 {time.time() - t0:.0f} 秒）")
        yield
    finally:
        fh.close()


def status_path(day):
    return os.path.join(SCHED_DIR, f"{day}.json")


def output_path(day, job):
    return os.path.join(SCHED_DIR, f"{day}_{job}.txt")


def load_status(day):
    try:
        with open(status_path(day), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError):
        return {}


def save_status(day, job, **fields):
    """读-改-写当天状态（持 status.lock，避免并发作业互相覆盖）。"""
    with lock("status", wait=30):
        st = load_status(day)
        cur = st.get(job) or {}
        cur.update(fields)
        st[job] = cur
        os.makedirs(SCHED_DIR, exist_ok=True)
        tmp = status_path(day) + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(st, f, ensure_ascii=False, indent=1)
        os.replace(tmp, status_path(day))
    return cur


def _sub(args, timeout):
    """子进程执行 main.py 子命令（每条都会经 main.py 记进 ops.log），返回 (rc, stdout, stderr)。"""
    try:
        p = subprocess.run([sys.executable, MAIN] + args, cwd=ROOT, capture_output=True,
                           text=True, timeout=timeout)
        return p.returncode, p.stdout, p.stderr
    except subprocess.TimeoutExpired:
        return 124, "", f"超时（{timeout} 秒）"


# ----------------------------------------------------------------- 快照
def snapshot_file(mode):
    return os.path.join(CACHE, f"snapshot_{mode}.json")


def fresh(path, max_age, now=None):
    """文件是今天写的、且不超过 max_age 秒。"""
    if not os.path.exists(path):
        return False
    now = now or time.time()
    mt = os.path.getmtime(path)
    same_day = datetime.date.fromtimestamp(mt) == datetime.date.fromtimestamp(now)
    return same_day and 0 <= now - mt <= max_age


def _archive_from_cache(mode, slot):
    """把刚抓到的 cache/snapshot_{mode}.json 按时点补归档（只在该时点还没有归档时）。"""
    import collect_snapshot as cs
    day = _today()
    dst = cs.snapshot_path(day, slot)
    if os.path.exists(dst):
        return
    try:
        with open(snapshot_file(mode), encoding="utf-8") as f:
            payload = json.load(f)
    except (OSError, json.JSONDecodeError):
        return
    if not payload.get("market"):
        return
    payload.update({"_slot": slot, "_mode": mode, "_collected_at": _now().strftime("%Y-%m-%d %H:%M:%S")})
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    tmp = dst + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=1, default=str)
    os.replace(tmp, dst)
    _log(f"已补归档 {os.path.basename(dst)}")


def run_snapshot(mode):
    """系统作业：采集并归档一个时点。premarket 固定归档为 09:00；intraday 按当前时刻就近匹配。"""
    import collect_snapshot as cs
    day = _today()
    job = "premarket" if mode == "premarket" else "snapshot"
    if mode != "premarket" and cs.match_slot(_now().hour * 60 + _now().minute) is None:
        _log("run snapshot: 当前不在任何采集窗口，跳过（不是故障）")
        return 0
    with lock("fetch"):
        t0 = time.time()
        with contextlib.redirect_stdout(sys.stderr):
            if mode == "premarket":
                path = cs.collect(slot=SLOT_OF_MODE["premarket"], mode="premarket")
            else:
                path = cs.collect()
        dt = round(time.time() - t0, 1)
    ok = bool(path)
    key = job if mode == "premarket" else f"snapshot_{os.path.basename(path)[9:13]}" if path else "snapshot_none"
    save_status(day, key, status="ok" if ok else "failed", ended=_now().isoformat(timespec="seconds"),
                elapsed=dt, file=os.path.relpath(path, ROOT) if path else None)
    _log(f"run {job}: {'ok ' + os.path.basename(path) if ok else '未归档（不在采集窗口或抓取失败，见上方输出）'}（{dt}s）")
    return 0 if ok else 1


def ensure_snapshot(mode, max_age=None):
    """agent 作业：打印可用的 {mode} 快照 JSON（复用或现抓），返回退出码。"""
    max_age = MAX_AGE[mode] if max_age is None else max_age
    p = snapshot_file(mode)
    try:
        with lock("fetch"):
            if fresh(p, max_age):
                age = int(time.time() - os.path.getmtime(p))
                _log(f"ensure {mode}: 复用系统采集的快照（{age} 秒前生成）")
                with open(p, encoding="utf-8") as f:
                    sys.stdout.write(f.read())
                sys.stdout.write("\n")
                return 0
            _log(f"ensure {mode}: 没有 {max_age} 秒内的快照，当场抓取")
            rc, out, err = _sub(["fetch", "snapshot", f"mode={mode}"], JOB_TIMEOUT["fetch"])
            if err:
                sys.stderr.write(err)
            sys.stdout.write(out)
            if rc == 0:
                slot = SLOT_OF_MODE.get(mode)
                if slot is None:
                    import collect_snapshot as cs
                    m = cs.match_slot(_now().hour * 60 + _now().minute)
                    slot = m[1] if m and m[2] == mode else None
                if slot:
                    _archive_from_cache(mode, slot)
            return rc
    except TimeoutError as e:
        _log(f"ensure {mode}: {e}，改为直接抓取")
        rc, out, err = _sub(["fetch", "snapshot", f"mode={mode}"], JOB_TIMEOUT["fetch"])
        sys.stderr.write(err)
        sys.stdout.write(out)
        return rc


# ----------------------------------------------------------------- 收盘
def _calib_summary(out):
    """calibrate 标准输出里「## 摘要（复盘消息用）」下面那一行。"""
    lines = out.splitlines()
    for i, ln in enumerate(lines):
        if ln.strip().startswith("## 摘要"):
            for nxt in lines[i + 1:]:
                if nxt.strip():
                    return nxt.strip()
    return ""


def run_close(day=None, skip_calibrate=False):
    """evaluate → calibrate → dashboard。输出全文写 cache/sched/<day>_close.txt，返回 (rc, 全文)。"""
    day = day or _today()
    started = time.time()
    save_status(day, "close", status="running", started=_now().isoformat(timespec="seconds"),
                started_ts=started)
    parts, res = [], {}

    rc, out, err = _sub(["evaluate", "--quiet"], JOB_TIMEOUT["evaluate"])
    res["evaluate"] = rc
    parts.append("== evaluate ==\n" + out.rstrip() + (("\n[stderr] " + err.strip()[-800:]) if rc and err else ""))
    non_trading = "非交易日" in out

    calib_line = ""
    if non_trading:
        res["calibrate"] = "skipped"
        parts.append("== calibrate ==\n非交易日，未校准")
    elif skip_calibrate:
        res["calibrate"] = "reused"
        prev = (load_status(day).get("close") or {}).get("calibrate_summary") or ""
        calib_line = prev
        parts.append("== calibrate ==\n今天已校准成功，未重跑\n## 摘要（复盘消息用）\n" + prev)
    else:
        rc2, out2, err2 = _sub(["calibrate"], JOB_TIMEOUT["calibrate"])
        res["calibrate"] = rc2
        calib_line = _calib_summary(out2)
        tail = "\n".join(out2.rstrip().splitlines()[-40:])
        parts.append("== calibrate ==\n" + tail + (("\n[stderr] " + err2.strip()[-800:]) if rc2 and err2 else ""))

    rc3, _, err3 = _sub(["dashboard"], JOB_TIMEOUT["dashboard"])
    res["dashboard"] = rc3
    parts.append("== dashboard ==\n" + ("已刷新" if rc3 == 0 else "刷新失败：" + err3.strip()[-300:]))

    text = "\n\n".join(parts) + "\n"
    os.makedirs(SCHED_DIR, exist_ok=True)
    with open(output_path(day, "close"), "w", encoding="utf-8") as f:
        f.write(text)
    core_ok = res["evaluate"] == 0 and res["calibrate"] in (0, "skipped", "reused")
    fields = dict(status="ok" if core_ok else "failed", ended=_now().isoformat(timespec="seconds"),
                  elapsed=round(time.time() - started, 1), steps=res, non_trading=non_trading)
    if res["calibrate"] == 0:
        fields["calibrate_summary"] = calib_line
        fields["calibrate_ok"] = True
    save_status(day, "close", **fields)
    _log(f"close: {fields['status']} {res}（{fields['elapsed']}s）")
    return (0 if core_ok else 1), text


def close_reusable(day, st=None):
    """今天的 close 结果还能不能直接用：成功过，且信号文件没在那次开始之后被改过。"""
    st = st if st is not None else (load_status(day).get("close") or {})
    if st.get("status") != "ok":
        return False, "今天还没有成功的收盘作业"
    sig = os.path.join(SIG_DIR, f"{day}.jsonl")
    if os.path.exists(sig) and os.path.getmtime(sig) > float(st.get("started_ts") or 0):
        return False, "收盘作业之后又有新的信号记录"
    if not os.path.exists(output_path(day, "close")):
        return False, "缺少上次的输出文件"
    return True, f"复用系统 {str(st.get('ended', ''))[11:16]} 的收盘作业结果"


def ensure_close(day=None):
    day = day or _today()
    with lock("close", wait=1200):
        ok, why = close_reusable(day)
        if ok:
            _log(f"ensure close: {why}")
            with open(output_path(day, "close"), encoding="utf-8") as f:
                sys.stdout.write(f"（{why}）\n\n" + f.read())
            return 0
        st = load_status(day).get("close") or {}
        skip = bool(st.get("calibrate_ok"))
        _log(f"ensure close: {why}，当场运行" + ("（calibrate 今天已成功，只重跑 evaluate / dashboard）" if skip else ""))
        rc, text = run_close(day, skip_calibrate=skip)
        sys.stdout.write(text)
        return rc


# ----------------------------------------------------------------- 其它作业
def run_catchup():
    day = _today()
    rc, out, err = _sub(["catchup"], JOB_TIMEOUT["catchup"])
    with open(output_path(day, "catchup"), "w", encoding="utf-8") as f:
        f.write(out + (("\n[stderr]\n" + err) if err else ""))
    save_status(day, "catchup", status="ok" if rc == 0 else "failed",
                ended=_now().isoformat(timespec="seconds"), rc=rc)
    _log(f"catchup: rc={rc} {out.strip().splitlines()[-1] if out.strip() else ''}")
    return rc


def cmd_run(job):
    day = _today()
    if job == "close":
        with lock("close", wait=1200):
            rc, _ = run_close(day)
        return rc
    if job == "premarket":
        return run_snapshot("premarket")
    if job == "snapshot":
        return run_snapshot("intraday")
    if job == "catchup":
        return run_catchup()
    print(f"未知作业 {job}；可用：premarket snapshot close catchup", file=sys.stderr)
    return 2


def cmd_ensure(job, argv):
    max_age = None
    if "--max-age" in argv:
        max_age = int(argv[argv.index("--max-age") + 1])
    if job in ("premarket", "intraday"):
        return ensure_snapshot(job, max_age)
    if job == "close":
        return ensure_close()
    print(f"未知作业 {job}；可用：premarket intraday close", file=sys.stderr)
    return 2


def cmd_status(day=None):
    day = day or _today()
    st = load_status(day)
    if not st:
        print(f"{day}：没有系统作业记录（cache/sched/{day}.json 不存在）")
        return 0
    print(f"{day} 系统作业状态：")
    for k in sorted(st):
        v = st[k]
        extra = v.get("file") or v.get("steps") or v.get("rc", "")
        print(f"  {k:<16} {v.get('status', '?'):<8} {str(v.get('ended', ''))[11:19]:<9} "
              f"{str(v.get('elapsed', '')) + 's' if v.get('elapsed') is not None else '':<8} {extra}")
    return 0


def cmd_jobs():
    with open(JOBS_FILE, encoding="utf-8") as f:
        d = json.load(f)
    for j in d["jobs"]:
        rep = f" 每 {j['every_min']} 分钟至 {j['until']}" if j.get("every_min") else ""
        print(f"  {j['name']:<20} {j['days']:<9} {j['at']}{rep:<18} → fw sched run {j['job']}   {j.get('desc', '')}")
    return 0


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] in ("-h", "--help", "help"):
        print(__doc__)
        return 0
    cmd, rest = argv[0], argv[1:]
    if cmd == "run" and rest:
        return cmd_run(rest[0])
    if cmd == "ensure" and rest:
        return cmd_ensure(rest[0], rest[1:])
    if cmd == "status":
        return cmd_status(rest[0] if rest else None)
    if cmd == "jobs":
        return cmd_jobs()
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main())
