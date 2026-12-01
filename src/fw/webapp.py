"""控制台网页服务（FastAPI，与 fw-daemon 同进程；只监听 127.0.0.1）：控制台页面 + 系统配置 / 运维 API。

  GET  /                          → /web/console.html
  GET  /web/<文件>                控制台页面（web/ 下的静态文件）
  GET  /api/console/<页签>       控制台数据：portfolio | watch | core | logs | operations（每次请求现读本地文件；
                                 带 ETag，请求头 If-None-Match 相同时返回 304）
  GET  /api/health                后台存活检查（看门狗用）
  GET  /api/status                运行模式、调度（下次触发 / 暂停 / 运行中）、今天的运行与步骤、最近命令
  GET  /api/configs               可在后台修改的配置清单
  GET  /api/config?name=<名>      读取一份配置（密钥字段脱敏）
  PUT  /api/config?name=<名>      保存：body {"text": "<JSON 文本>"} → 解析 → 逐文件校验 → 备份旧版本 → 原子写
  POST /api/run                   手动触发：{flow, date?, slot?, force?, no_llm?} → 写命令队列，后台立即执行
  POST /api/pause | /api/resume   暂停 / 恢复某个作业的定时：{flow}
  GET  /api/command?id=<号>       命令执行结果

写操作必须带请求头 X-FW-Console: 1，且 Host 必须是本机（防跨站请求与 DNS 重绑定）。
配置保存前的旧版本在 ~/.fate-wheel/backup/config/，每次修改写系统运行日志（<log_dir>/<日>/ops.log，logger=config）。
接口处理函数都是同步函数，在 Web 框架自己的线程池里执行，不占后台作业线程、不阻塞事件循环。
（本模块不用 from __future__ import annotations：FastAPI 要在运行时解析 create_app 内导入的 Request 注解。）
"""
import datetime as dt
import hashlib
import json
import os
import re
import sys
import urllib.parse

from fw import common as C

BACKUP_DIR = os.path.expanduser("~/.fate-wheel/backup/config")
MASK = "••••••"
SECRET_KEYS = {"token", "secret", "password", "api_key", "app_secret", "webhook", "access_token"}
FLOWS = ("premarket", "intraday", "close", "weekly", "stock_selection", "maintenance")
STATIC = {"web": os.path.join(C.ROOT, "web")}
TYPES = {".html": "text/html; charset=utf-8", ".js": "application/javascript; charset=utf-8", ".css": "text/css; charset=utf-8",
         ".json": "application/json; charset=utf-8", ".png": "image/png", ".svg": "image/svg+xml", ".ico": "image/x-icon"}


def web_cfg() -> dict:
    return {"host": "127.0.0.1", "port": 8765, **(C.system_config().get("web") or {})}


def url() -> str:
    return f"http://localhost:{web_cfg()['port']}/web/console.html"


# ================================================================ 校验（逐文件；通不过抛 ValueError，信息给页面）

def _v_system(doc, _tmp):
    if doc.get("mode") not in ("live", "shadow"):
        raise ValueError("mode 只能是 live 或 shadow")
    for k in ("shadow_dir", "daily_dir", "db_path"):
        if not isinstance(doc.get(k), str) or not doc[k]:
            raise ValueError(f"缺少 {k}")
    if not re.fullmatch(r"\d{2}:\d{2}", str(doc.get("decide_not_before", "08:45"))):
        raise ValueError("decide_not_before 格式应为 HH:MM")
    port = (doc.get("web") or {}).get("port", 8765)
    if not isinstance(port, int) or not 1024 <= port <= 65535:
        raise ValueError("web.port 应为 1024–65535 的整数")
    dm = doc.get("daemon") or {}
    if not isinstance(dm, dict):
        raise ValueError("daemon 应为对象")
    if "threads" in dm and (not isinstance(dm["threads"], int) or not 2 <= dm["threads"] <= 16):
        raise ValueError("daemon.threads 应为 2–16 的整数")
    if "lookback_hours" in dm and (C.to_float(dm["lookback_hours"]) is None or not 0 <= C.to_float(dm["lookback_hours"]) <= 168):
        raise ValueError("daemon.lookback_hours 应为 0–168")
    if "poll_seconds" in dm and (C.to_float(dm["poll_seconds"]) is None or not 0.2 <= C.to_float(dm["poll_seconds"]) <= 10):
        raise ValueError("daemon.poll_seconds 应为 0.2–10")


def _v_llm(doc, _tmp):
    for ref in ("default",):
        m = doc.get(ref)
        if not isinstance(m, dict) or not m.get("model") or not m.get("api_key_env"):
            raise ValueError(f"{ref} 需要 model 与 api_key_env（只写环境变量名，Key 本身放 ~/.config/fate-wheel/env）")
    for k, v in (doc.get("tasks") or {}).items():
        if not isinstance(v, dict):
            raise ValueError(f"tasks.{k} 应为对象")


def _v_notify(doc, _tmp):
    if doc.get("channel") not in ("feishu", "wechat", "none"):
        raise ValueError("channel 只能是 feishu / wechat / none")


def _v_guards(_doc, tmp):
    from fw.flows import common as G
    G.load_rules(tmp)


def _v_holidays(doc, _tmp):
    def ok(d):
        try:
            return re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(d)) and dt.date.fromisoformat(d)
        except ValueError:
            return False
    bad = [d for d in doc.get("closed") or [] if not ok(d)]
    if bad or not isinstance(doc.get("closed"), list):
        raise ValueError(f"closed 应为 YYYY-MM-DD 日期列表；有问题的：{bad[:5]}")


def _v_rules(doc, _tmp):
    sl = doc.get("sleeves") or {}
    fr = [C.to_float((sl.get(k) or {}).get("budget_frac")) for k in ("core", "trade")]
    if any(x is None or not 0 <= x <= 1 for x in fr):
        raise ValueError("sleeves.core / sleeves.trade 的 budget_frac 必须是 0–1 的数")
    if sum(fr) > 1 + 1e-9:
        raise ValueError(f"两仓 budget_frac 之和 {sum(fr):g} 超过 1")


def _v_sector_groups(doc, _tmp):
    gs = doc.get("groups")
    if not isinstance(gs, list) or not gs:
        raise ValueError("groups 应为非空列表")
    seen = set()
    for g in gs:
        name = (g or {}).get("name")
        if not name or name in seen:
            raise ValueError(f"分组名为空或重复：{name}")
        seen.add(name)
        ind, con = g.get("industries"), g.get("concepts")
        if bool(ind) == bool(con):
            raise ValueError(f"{name}：industries 与 concepts 只能写其中一个（行业和概念成分股重叠，混加会重复计算）")
        lst = ind or con
        if not isinstance(lst, list) or not all(isinstance(x, str) and x for x in lst):
            raise ValueError(f"{name}：板块名应为字符串列表")


def _v_universe(doc, _tmp):
    sel = doc.get("selection") or {}
    for k in ("watch_size", "screen_batch", "verdict_batch", "max_drill"):
        if not isinstance(sel.get(k), int) or sel[k] <= 0:
            raise ValueError(f"selection.{k} 应为正整数")
    slots = sel.get("sleeve_slots") or {}
    if sum(int(v) for v in slots.values()) != sel["watch_size"]:
        raise ValueError(f"selection.sleeve_slots 之和应等于 watch_size（{sel['watch_size']}）")
    from fw import selection_themes as TH
    th = doc.get("themes") or {}
    if "only_themed" in th and not isinstance(th["only_themed"], bool):
        raise ValueError("themes.only_themed 应为 true / false")
    for k, v in th.items():
        if k == "only_themed":
            continue
        if k not in TH.DEFAULTS:
            raise ValueError(f"themes 里没有 {k}（可用：{'、'.join(x for x in TH.DEFAULTS if x != 'only_themed')}）")
        bad = [f"{k}.{kk}" for kk, vv in (v or {}).items() if kk not in TH.DEFAULTS[k] or C.to_float(vv) is None]
        if bad:
            raise ValueError(f"themes 参数名或数值不对：{'、'.join(bad)}")


def _v_registry(_doc, tmp):
    from fw.signals import registry as RG
    for e in RG.load(tmp)["signals"]:
        if e.get("analyzer") and not os.path.exists(os.path.join(C.ROOT, e["analyzer"])):
            raise ValueError(f"{e['id']}：analyzer 文件不存在 {e['analyzer']}")


def _v_object(_doc, _tmp):
    pass


def _v_monitor(doc, _tmp):
    from fw import monitor
    monitor.validate(doc)


CONFIGS = [
    {"name": "system", "path": "config/system.json", "group": "运行配置", "title": "运行模式与路径", "check": _v_system,
     "note": "mode 等改动下次运行生效；web、daemon（线程池 / 补偿回看 / 轮询间隔）改动需重启后台（fw start）"},
    {"name": "llm", "path": "config/llm.json", "group": "运行配置", "title": "模型与各任务的调用参数", "check": _v_llm,
     "note": "只写环境变量名，API Key 放 ~/.config/fate-wheel/env"},
    {"name": "notify", "path": "config/notify.json", "group": "运行配置", "title": "通知渠道", "check": _v_notify, "note": ""},
    {"name": "guards", "path": "config/guards.json", "group": "运行配置", "title": "各 flow 的守卫（日历 / 时间窗 / 去重 / 前置条件）",
     "check": _v_guards, "note": "定时时间在 src/fw/flows/schedule.py（改了要重启后台），不在这里"},
    {"name": "holidays", "path": "config/holidays.json", "group": "运行配置", "title": "休市日", "check": _v_holidays, "note": ""},
    {"name": "monitor", "path": "config/monitor.json", "group": "运行配置", "title": "实时盯盘（采样、触发策略、各规则阈值）",
     "check": _v_monitor, "note": "下一次采样生效，不用重启后台；说明见 docs/refactor/realtime_monitor_design.md"},
    {"name": "rules_params", "path": "data/config/rules_params.json", "group": "规则参数", "title": "规则参数（两仓比例、阈值等）",
     "check": _v_rules, "note": "两仓 budget_frac 之和不超过 1"},
    {"name": "risk_policy", "path": "data/config/risk_policy.json", "group": "规则参数", "title": "组合风险策略", "check": _v_object, "note": ""},
    {"name": "policy_signals", "path": "data/config/policy_signals.json", "group": "规则参数", "title": "政策信号事件", "check": _v_object, "note": ""},
    {"name": "core_sleeves", "path": "data/config/core_sleeves.json", "group": "规则参数", "title": "长线仓归属（core_auto 缺失时的兜底）",
     "check": _v_object, "note": ""},
    {"name": "universe", "path": "signals/universe.json", "group": "选股与信号", "title": "周度选股候选池与参数", "check": _v_universe, "note": ""},
    {"name": "sector_groups", "path": "signals/sector_groups.json", "group": "选股与信号", "title": "分行业资金的关注分组",
     "check": _v_sector_groups, "note": "名称须与新浪板块名一致（拼错的会在信号卡与控制台的数据缺口里列出）；下次盘前 / 盘中生效"},
    {"name": "registry", "path": "signals/registry.json", "group": "选股与信号", "title": "信号注册表", "check": _v_registry,
     "note": "新增信号要同时提供 prompts/analyzers/ 下的说明文件"},
]
BY_NAME = {c["name"]: c for c in CONFIGS}


# ================================================================ 配置读写

def _mask(o):
    if isinstance(o, dict):
        return {k: (MASK if k.lower() in SECRET_KEYS and isinstance(v, str) and v else _mask(v)) for k, v in o.items()}
    if isinstance(o, list):
        return [_mask(v) for v in o]
    return o


def _unmask(new, old):
    """保存时脱敏占位原样回传的字段恢复成原值（不在页面上暴露也不会被误清空）。"""
    if isinstance(new, dict):
        return {k: (old.get(k) if v == MASK and isinstance(old, dict) else _unmask(v, (old or {}).get(k) if isinstance(old, dict) else None))
                for k, v in new.items()}
    if isinstance(new, list):
        return [_unmask(v, old[i] if isinstance(old, list) and i < len(old) else None) for i, v in enumerate(new)]
    return new


def read_config(name: str) -> dict:
    c = BY_NAME[name]
    p = os.path.join(C.ROOT, c["path"])
    with open(p, encoding="utf-8") as f:
        doc = json.load(f)
    st = os.stat(p)
    return {"name": name, "path": c["path"], "title": c["title"], "group": c["group"], "note": c["note"],
            "text": json.dumps(_mask(doc), ensure_ascii=False, indent=2), "mtime": int(st.st_mtime)}


def save_config(name: str, text: str, mtime: int | None = None) -> dict:
    c = BY_NAME[name]
    p = os.path.join(C.ROOT, c["path"])
    with open(p, encoding="utf-8") as f:
        raw_old = f.read()
    old = json.loads(raw_old)
    if mtime is not None and int(os.stat(p).st_mtime) != int(mtime):
        raise ValueError("文件在你打开之后被改过（可能是系统或命令行），请重新加载后再改")
    try:
        doc = json.loads(text)
    except json.JSONDecodeError as e:
        raise ValueError(f"JSON 格式错误：第 {e.lineno} 行第 {e.colno} 列：{e.msg}") from None
    if not isinstance(doc, dict):
        raise ValueError("顶层必须是 JSON 对象")
    doc = _unmask(doc, old)
    if doc == old:
        return {"saved": False, "message": "内容没有变化"}
    body = json.dumps(doc, ensure_ascii=False, indent=2) + "\n"
    tmp = p + ".check.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(body)
    try:
        c["check"](doc, tmp)
    except Exception as e:  # noqa: BLE001  校验失败原样告诉页面，不写文件
        raise ValueError(f"校验未通过：{e}") from None
    finally:
        os.remove(tmp)
    os.makedirs(BACKUP_DIR, exist_ok=True)
    bak = os.path.join(BACKUP_DIR, f"{name}-{dt.datetime.now():%Y%m%d-%H%M%S}.json")
    with open(bak, "w", encoding="utf-8") as f:
        f.write(raw_old)
    C.write_json_atomic(p, doc)
    changed = sorted(k for k in set(doc) | set(old) if doc.get(k) != old.get(k))
    _log().info("CONFIG %s 已修改：%s；旧版本 %s", c["path"], "、".join(changed)[:300], bak, extra={"file_only": True})
    hint = ""
    if name == "system" and any(doc.get(k) != old.get(k) for k in ("web", "daemon")):
        hint = "web / daemon 设置已变：重启后台（fw start）后生效"
    return {"saved": True, "backup": bak, "changed": changed, "hint": hint, "mtime": int(os.stat(p).st_mtime)}


def _log():
    from fw.util import logroll
    logroll.ops_start()
    return logroll.logger("config")


# ================================================================ 运维

def _short(v):
    return str(v)[:19].replace("T", " ") if v else v


def status(daemon=None) -> dict:
    """运行模式 + 调度状态（后台进程内存中）+ 今天的运行与步骤（fw.db）+ 最近命令。"""
    from fw import control
    from fw.store import db
    d = C.today_str()
    with db.session() as conn:
        runs = db.rows(conn, "SELECT run_id, flow, trigger, scheduled_at, started_at, ended_at, status, phase FROM job_runs "
                             "WHERE trade_date=? OR substr(started_at, 1, 10)=? ORDER BY started_at", (d, d))
        steps = db.rows(conn, "SELECT run_id, step, attempt, status, started_at, ended_at, error FROM job_steps "
                              "WHERE substr(started_at, 1, 10)=? ORDER BY started_at", (d,))
    by_run = {}
    for s in steps:
        by_run.setdefault(s["run_id"], []).append({k: _short(v) if k.endswith("_at") else v for k, v in s.items() if k != "run_id"})
    out_runs = [{**{k: _short(v) if k.endswith("_at") else v for k, v in r.items()}, "steps": by_run.get(r["run_id"], [])}
                for r in runs]
    ds = daemon.status() if daemon else None
    return {"mode": C.system_config().get("mode"), "today": d, "flows": list(FLOWS), "daemon": ds,
            "running": [f"{j['job']}（{j['running']}）" for j in (ds or {}).get("jobs", []) if j["running"]],
            "runs": out_runs, "commands": control.recent(10)}


def _wake(daemon):
    if daemon is not None:
        daemon.wake()


def run_flow(body: dict, daemon=None) -> dict:
    """手动触发：写命令队列，等后台接手（最多 3 秒）再返回，被拒绝（同名作业正在跑）时页面立即能看到原因。"""
    from fw import control
    flow = body.get("flow")
    if flow not in FLOWS:
        raise ValueError(f"不支持的 flow：{flow}")
    payload = {"trigger": "console"}
    if body.get("date"):
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", body["date"]):
            raise ValueError("日期格式应为 YYYY-MM-DD")
        payload["trade_date"] = body["date"]
    if flow == "intraday":
        if not re.fullmatch(r"\d{2}:\d{2}", body.get("slot") or ""):
            raise ValueError("盘中需要时点，格式 HH:MM")
        payload["slot"] = body["slot"]
    if body.get("force"):
        payload["force"] = True
    if body.get("no_llm") and flow != "stock_selection":
        payload["decide_llm"] = False
    cid = control.enqueue(flow, "run", payload)
    _wake(daemon)
    cmd = control.wait(cid, timeout=3, until=("running", "done", "failed"))
    _log().info("RUN %s %s → 命令 %s %s", flow, payload, cid, cmd and cmd["status"], extra={"file_only": True})
    if cmd and cmd["status"] == "failed":
        raise ValueError(f"后台拒绝：{cmd['error']}")
    return {"command_id": cid, "status": cmd and cmd["status"],
            "hint": "" if cmd and cmd["status"] != "pending" else "后台 3 秒内没有接手：确认 fw-daemon 在运行（fw ctl status）"}


def pause_flow(body: dict, paused: bool, daemon=None) -> dict:
    from fw import control
    from fw.flows.schedule import JOBS
    flow = body.get("flow")
    if flow not in JOBS:
        raise ValueError(f"没有这个作业：{flow}")
    cid = control.enqueue(flow, "pause" if paused else "resume")
    _wake(daemon)
    cmd = control.wait(cid, timeout=3)
    _log().info("%s %s → 命令 %s", "PAUSE" if paused else "RESUME", flow, cid, extra={"file_only": True})
    return {"command_id": cid, "flow": flow, "paused": paused, "status": cmd and cmd["status"]}


# ================================================================ HTTP（FastAPI）

WRITE_DENIED = "拒绝：写操作只接受本机控制台页面发起的请求"
MAX_BODY = 2_000_000


def _host_ok(host: str | None) -> bool:
    return (host or "").rsplit(":", 1)[0].strip("[]") in ("localhost", "127.0.0.1", "::1")


def console_body(name: str) -> tuple[bytes, str]:
    from fw import console as K
    body = json.dumps(K.section(name), ensure_ascii=False, default=str).encode("utf-8")
    return body, '"' + hashlib.sha1(body).hexdigest()[:20] + '"'


def static_path(path: str) -> str | None:
    """/web/<文件> → 本地路径；越出 web/ 目录返回空串（403），不存在返回 None（404）。"""
    base = STATIC["web"]
    fp = os.path.normpath(os.path.join(base, urllib.parse.unquote(path)))
    if not fp.startswith(base + os.sep):
        return ""
    return fp if os.path.isfile(fp) else None


def create_app(daemon=None):
    from fastapi import FastAPI, Request
    from fastapi.responses import JSONResponse, RedirectResponse, Response
    from starlette.concurrency import run_in_threadpool

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    nostore = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}

    def js(code, obj, headers=None):
        return JSONResponse(json.loads(json.dumps(obj, ensure_ascii=False, default=str)), code, headers={**nostore, **(headers or {})})

    async def call(fn, *args):
        """同步业务函数放到 Web 线程池；ValueError → 400（原因给页面），其余 → 500。"""
        try:
            return js(200, await run_in_threadpool(fn, *args))
        except ValueError as e:
            return js(400, {"error": str(e)})
        except Exception as e:  # noqa: BLE001
            return js(500, {"error": f"{type(e).__name__}: {e}"})

    async def body_of(request: Request) -> dict:
        raw = await request.body()
        if len(raw) > MAX_BODY:
            raise ValueError("请求太大")
        try:
            doc = json.loads(raw or b"{}")
        except ValueError:
            raise ValueError("请求体不是 JSON") from None
        if not isinstance(doc, dict):
            raise ValueError("请求体应为 JSON 对象")
        return doc

    @app.middleware("http")
    async def guard(request: Request, call_next):
        if not _host_ok(request.headers.get("host")):
            return Response(b"forbidden", 403, media_type="text/plain")
        if request.method not in ("GET", "HEAD") and request.headers.get("x-fw-console") != "1":
            return js(403, {"error": WRITE_DENIED})
        if int(request.headers.get("content-length") or 0) > MAX_BODY:
            return js(413, {"error": "请求太大"})
        return await call_next(request)

    @app.get("/")
    @app.get("/web")
    @app.get("/web/")
    def index():
        return RedirectResponse("/web/console.html", 302)

    @app.get("/api/health")
    def health():
        return js(200, {"ok": True, "pid": os.getpid(), "daemon": daemon is not None,
                        "scheduler": bool(daemon and daemon.scheduler and daemon.scheduler.running), "at": C.iso()})

    @app.get("/api/status")
    async def api_status():
        return await call(status, daemon)

    @app.get("/api/configs")
    def api_configs():
        return js(200, [{k: c[k] for k in ("name", "path", "group", "title", "note")} for c in CONFIGS])

    @app.get("/api/config")
    async def api_config(name: str = ""):
        if name not in BY_NAME:
            return js(404, {"error": f"没有这份配置：{name}"})
        return await call(read_config, name)

    @app.put("/api/config")
    async def api_save(request: Request, name: str = ""):
        if name not in BY_NAME:
            return js(404, {"error": "not found"})
        try:
            b = await body_of(request)
        except ValueError as e:
            return js(400, {"error": str(e)})
        return await call(save_config, name, b.get("text") or "", b.get("mtime"))

    @app.post("/api/run")
    async def api_run(request: Request):
        try:
            b = await body_of(request)
        except ValueError as e:
            return js(400, {"error": str(e)})
        return await call(run_flow, b, daemon)

    @app.post("/api/pause")
    async def api_pause(request: Request):
        try:
            b = await body_of(request)
        except ValueError as e:
            return js(400, {"error": str(e)})
        return await call(pause_flow, b, True, daemon)

    @app.post("/api/resume")
    async def api_resume(request: Request):
        try:
            b = await body_of(request)
        except ValueError as e:
            return js(400, {"error": str(e)})
        return await call(pause_flow, b, False, daemon)

    @app.get("/api/command")
    async def api_command(id: int = 0):  # noqa: A002
        from fw import control
        r = await run_in_threadpool(control.get, id)
        return js(200, r) if r else js(404, {"error": f"没有这条命令：{id}"})

    # 手工候选名单（fw.cands）：控制台候选区手动加入 / 移出股票
    @app.get("/api/cands")
    async def api_cands():
        from fw import cands
        return await call(cands.rows)

    @app.post("/api/cands")
    async def api_cands_add(request: Request):
        from fw import cands
        try:
            b = await body_of(request)
        except ValueError as e:
            return js(400, {"error": str(e)})
        return await call(lambda: cands.add(b.get("codes") or b.get("code") or "", name=str(b.get("name") or ""),
                                            note=str(b.get("note") or ""), by="console"))

    @app.post("/api/cands/remove")
    async def api_cands_rm(request: Request):
        from fw import cands
        try:
            b = await body_of(request)
        except ValueError as e:
            return js(400, {"error": str(e)})
        return await call(lambda: cands.remove(b.get("codes") or b.get("code") or "", by="console"))

    # 当天个股建议已读 / 未读（fw.advices）：持仓总览「今日个股建议」卡片；action 省略 = 这只股全部动作
    @app.post("/api/advices/read")
    async def api_advices_read(request: Request):
        from fw import advices
        try:
            b = await body_of(request)
        except ValueError as e:
            return js(400, {"error": str(e)})
        return await call(lambda: advices.set_read(b.get("code") or "", b.get("action") or None, read=b.get("read", True) is not False,
                                                   trade_date=b.get("date") or None, by="console"))

    @app.get("/api/console/{name}")
    async def api_console(name: str, request: Request):
        from fw import console as K
        if name not in K.SECTIONS:
            return js(404, {"error": f"没有这个页签的数据：{name}"})
        try:
            body, tag = await run_in_threadpool(console_body, name)
        except Exception as e:  # noqa: BLE001
            return js(500, {"error": f"{type(e).__name__}: {e}"})
        if request.headers.get("if-none-match") == tag:
            return Response(status_code=304, headers={**nostore, "ETag": tag})
        return Response(body, 200, media_type="application/json; charset=utf-8", headers={**nostore, "ETag": tag})

    @app.get("/web/{path:path}")
    def web_file(path: str):
        fp = static_path(path)
        if fp == "":
            return Response(b"forbidden", 403, media_type="text/plain")
        if fp is None:
            return Response(b"not found", 404, media_type="text/plain")
        with open(fp, "rb") as f:
            data = f.read()
        return Response(data, 200, media_type=TYPES.get(os.path.splitext(fp)[1], "application/octet-stream"), headers=nostore)

    @app.api_route("/{path:path}", methods=["GET", "HEAD", "POST", "PUT", "DELETE", "PATCH"])
    def not_found(path: str):
        return Response(b"not found", 404, media_type="text/plain")

    return app


def main(argv=None) -> int:
    """fw web：就是后台本体（调度 + 控制台），前台运行便于排障；不能与 systemd 的 fw-daemon 同时运行（端口冲突）。"""
    from fw import daemon
    return daemon.main(argv)


if __name__ == "__main__":
    sys.exit(main())
