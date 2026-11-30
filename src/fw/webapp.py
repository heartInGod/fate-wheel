"""控制台网页服务：控制台页面 + 系统配置 / 运维 API（systemd 服务 fw-web，由 fw start 启动；只监听 127.0.0.1）。

  GET  /                          → /web/console.html
  GET  /web/<文件>                控制台页面（web/ 下的静态文件）
  GET  /api/console/<页签>       控制台数据：portfolio | watch | core | logs | operations（每次请求现读本地文件；
                                 带 ETag，请求头 If-None-Match 相同时返回 304）
  GET  /api/status                服务状态、运行模式、今天各 flow 的运行
  GET  /api/configs               可在后台修改的配置清单
  GET  /api/config?name=<名>      读取一份配置（密钥字段脱敏）
  PUT  /api/config?name=<名>      保存：body {"text": "<JSON 文本>"} → 解析 → 逐文件校验 → 备份旧版本 → 原子写
  POST /api/run                   手动触发 flow：{flow, date?, slot?, force?, no_llm?}，经 Prefect 部署提交给 worker
  POST /api/restart               重启 Prefect server + worker（不重启网页服务自身）

写操作必须带请求头 X-FW-Console: 1，且 Host 必须是本机（防跨站请求与 DNS 重绑定）。
配置保存前的旧版本在 ~/.fate-wheel/backup/config/，每次修改写系统运行日志（logs/<日>/ops.log，logger=config）。
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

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
    if doc.get("ledger_source") not in ("csv", "sqlite"):
        raise ValueError("ledger_source 只能是 csv 或 sqlite")
    for k in ("shadow_dir", "daily_dir", "db_path", "prefect_api"):
        if not isinstance(doc.get(k), str) or not doc[k]:
            raise ValueError(f"缺少 {k}")
    if not re.fullmatch(r"\d{2}:\d{2}", str(doc.get("decide_not_before", "08:45"))):
        raise ValueError("decide_not_before 格式应为 HH:MM")
    port = (doc.get("web") or {}).get("port", 8765)
    if not isinstance(port, int) or not 1024 <= port <= 65535:
        raise ValueError("web.port 应为 1024–65535 的整数")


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


CONFIGS = [
    {"name": "system", "path": "config/system.json", "group": "运行配置", "title": "运行模式与路径", "check": _v_system,
     "note": "mode 改动后需重新注册部署（fw flows deploy）才会更新部署标签；其余改动下次运行生效"},
    {"name": "llm", "path": "config/llm.json", "group": "运行配置", "title": "模型与各任务的调用参数", "check": _v_llm,
     "note": "只写环境变量名，API Key 放 ~/.config/fate-wheel/env"},
    {"name": "notify", "path": "config/notify.json", "group": "运行配置", "title": "通知渠道", "check": _v_notify, "note": ""},
    {"name": "guards", "path": "config/guards.json", "group": "运行配置", "title": "各 flow 的守卫（日历 / 时间窗 / 去重 / 前置条件）",
     "check": _v_guards, "note": "定时时间在 src/fw/flows/deployments.py，不在这里"},
    {"name": "holidays", "path": "config/holidays.json", "group": "运行配置", "title": "休市日", "check": _v_holidays, "note": ""},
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
    if name == "system" and doc.get("mode") != old.get("mode"):
        hint = "运行模式已变：需要重新注册部署（fw flows deploy）"
    return {"saved": True, "backup": bak, "changed": changed, "hint": hint, "mtime": int(os.stat(p).st_mtime)}


def _log():
    from fw.util import logroll
    logroll.ops_start()
    return logroll.logger("config")


# ================================================================ 运维

def status() -> dict:
    from fw import service as SV
    runs = []
    try:
        from fw.store import db
        with db.session() as conn:
            runs = [dict(r) for r in conn.execute(
                "SELECT flow, scheduled_at, started_at, ended_at, status FROM job_runs WHERE trade_date=? ORDER BY started_at",
                (C.today_str(),)).fetchall()]
    except Exception:  # noqa: BLE001
        pass
    return {"mode": C.system_config().get("mode"), "service": SV.status_line(), "running": SV.running_flows(),
            "server": SV.is_active(SV.SERVER), "worker": SV.is_active(SV.WORKER), "today": C.today_str(),
            "runs": [{k: (str(v)[:19].replace("T", " ") if v else v) for k, v in r.items()} for r in runs], "flows": list(FLOWS)}


def run_flow(body: dict) -> dict:
    flow = body.get("flow")
    if flow not in FLOWS:
        raise ValueError(f"不支持的 flow：{flow}")
    args = [sys.executable, os.path.join(C.ROOT, "main.py"), "ctl", "run", flow]
    if body.get("date"):
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", body["date"]):
            raise ValueError("日期格式应为 YYYY-MM-DD")
        args += ["--date", body["date"]]
    if flow == "intraday":
        if not re.fullmatch(r"\d{2}:\d{2}", body.get("slot") or ""):
            raise ValueError("盘中需要时点，格式 HH:MM")
        args += ["--slot", body["slot"]]
    if body.get("force"):
        args.append("--force")
    if body.get("no_llm") and flow != "stock_selection":
        args.append("--no-llm")
    r = subprocess.run(args, cwd=C.ROOT, capture_output=True, text=True, timeout=120)
    if r.returncode != 0:
        raise ValueError(f"提交失败（rc={r.returncode}）：{(r.stderr or r.stdout).strip()[-400:]}")
    try:
        out = json.loads(r.stdout[r.stdout.index("{"):])
    except ValueError:
        out = {"output": r.stdout.strip()[-400:]}
    _log().info("RUN %s %s → %s", flow, " ".join(args[5:]), out.get("flow_run_id"), extra={"file_only": True})
    return out


_restart_state = {"running": False, "result": None}


def restart() -> dict:
    from fw import service as SV
    if _restart_state["running"]:
        raise ValueError("正在重启，请稍候")
    busy = SV.running_flows()

    def job():
        _restart_state.update(running=True, result=None)
        try:
            _restart_state["result"] = {"rc": SV.restart_backend(), "service": SV.status_line(), "at": C.iso()}
        finally:
            _restart_state["running"] = False
    threading.Thread(target=job, daemon=True).start()
    _log().info("RESTART 网页发起重启（中断：%s）", "、".join(busy) or "无", extra={"file_only": True})
    return {"started": True, "interrupted": busy}


# ================================================================ HTTP

class Handler(BaseHTTPRequestHandler):
    server_version = "fate-wheel"

    def log_message(self, fmt, *args):  # 访问日志不刷屏
        pass

    def _send(self, code, body: bytes, ctype="application/json; charset=utf-8", extra=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code, obj):
        self._send(code, json.dumps(obj, ensure_ascii=False, default=str).encode("utf-8"))

    def _host_ok(self) -> bool:
        host = (self.headers.get("Host") or "").rsplit(":", 1)[0].strip("[]")
        return host in ("localhost", "127.0.0.1", "::1")

    def _body(self) -> dict:
        n = int(self.headers.get("Content-Length") or 0)
        if n > 2_000_000:
            raise ValueError("请求太大")
        return json.loads(self.rfile.read(n) or b"{}")

    def do_GET(self):  # noqa: N802
        if not self._host_ok():
            return self._send(403, b"forbidden", "text/plain")
        u = urllib.parse.urlparse(self.path)
        q = urllib.parse.parse_qs(u.query)
        try:
            if u.path in ("/", "/web", "/web/"):
                return self._send(302, b"", extra={"Location": "/web/console.html"})
            if u.path.startswith("/api/console/"):
                return self._console(u.path[len("/api/console/"):])
            if u.path == "/api/status":
                return self._json(200, {**status(), "restart": _restart_state})
            if u.path == "/api/configs":
                return self._json(200, [{k: c[k] for k in ("name", "path", "group", "title", "note")} for c in CONFIGS])
            if u.path == "/api/config":
                name = (q.get("name") or [""])[0]
                if name not in BY_NAME:
                    return self._json(404, {"error": f"没有这份配置：{name}"})
                return self._json(200, read_config(name))
            return self._static(u.path)
        except Exception as e:  # noqa: BLE001
            return self._json(500, {"error": f"{type(e).__name__}: {e}"})

    def _write_ok(self) -> bool:
        if not self._host_ok() or self.headers.get("X-FW-Console") != "1":
            self._json(403, {"error": "拒绝：写操作只接受本机控制台页面发起的请求"})
            return False
        return True

    def do_PUT(self):  # noqa: N802
        if not self._write_ok():
            return
        u = urllib.parse.urlparse(self.path)
        name = (urllib.parse.parse_qs(u.query).get("name") or [""])[0]
        if u.path != "/api/config" or name not in BY_NAME:
            return self._json(404, {"error": "not found"})
        try:
            b = self._body()
            return self._json(200, save_config(name, b.get("text") or "", b.get("mtime")))
        except ValueError as e:
            return self._json(400, {"error": str(e)})
        except Exception as e:  # noqa: BLE001
            return self._json(500, {"error": f"{type(e).__name__}: {e}"})

    def do_POST(self):  # noqa: N802
        if not self._write_ok():
            return
        u = urllib.parse.urlparse(self.path)
        try:
            if u.path == "/api/run":
                return self._json(200, run_flow(self._body()))
            if u.path == "/api/restart":
                return self._json(200, restart())
            return self._json(404, {"error": "not found"})
        except (ValueError, subprocess.TimeoutExpired) as e:
            return self._json(400, {"error": str(e)})
        except Exception as e:  # noqa: BLE001
            return self._json(500, {"error": f"{type(e).__name__}: {e}"})

    def _console(self, name: str):
        from fw import console as K
        if name not in K.SECTIONS:
            return self._json(404, {"error": f"没有这个页签的数据：{name}"})
        body = json.dumps(K.section(name), ensure_ascii=False, default=str).encode("utf-8")
        tag = '"' + hashlib.sha1(body).hexdigest()[:20] + '"'
        if self.headers.get("If-None-Match") == tag:
            return self._send(304, b"", extra={"ETag": tag})
        return self._send(200, body, extra={"ETag": tag})

    def _static(self, path: str):
        if path.startswith("/web/"):
            base = STATIC["web"]
            fp = os.path.normpath(os.path.join(base, urllib.parse.unquote(path[len("/web/"):])))
            if not fp.startswith(base + os.sep):
                return self._send(403, b"forbidden", "text/plain")
        else:
            return self._send(404, b"not found", "text/plain")
        if not os.path.isfile(fp):
            return self._send(404, b"not found", "text/plain")
        with open(fp, "rb") as f:
            data = f.read()
        return self._send(200, data, TYPES.get(os.path.splitext(fp)[1], "application/octet-stream"))


def serve(host=None, port=None):
    cfg = web_cfg()
    host, port = host or cfg["host"], int(port or cfg["port"])
    httpd = ThreadingHTTPServer((host, port), Handler)
    print(f"fate-wheel 控制台：http://localhost:{port}/web/console.html（监听 {host}:{port}）", flush=True)
    try:
        httpd.serve_forever()
    finally:
        httpd.server_close()


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    port = int(argv[argv.index("--port") + 1]) if "--port" in argv else None
    serve(port=port)
    return 0


if __name__ == "__main__":
    sys.exit(main())
