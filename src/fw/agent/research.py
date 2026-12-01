"""联网检索作业 research_digest（第 5.6 节）：代码生成问题 → 逐个 `mcode exec` → 来源校验 → 工具审计 → 落盘。

失败按数据缺失降级（返回 ok=False，不抛异常），不阻塞盘前决策。
实测教训：系统提示词必须写明英文字段名、禁止代码块，否则 STRUCTURED_OUTPUT_INVALID。
运行隔离：system.json research.run_as_user 配置独立 Linux 用户时用 `sudo -n -u <user>` 运行（需预先配置 sudoers），
工作目录每天新建空目录；输出只从 stream-json 读取，不让检索进程碰项目目录。
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import shutil
import subprocess
import tempfile
from urllib.parse import urlparse

from fw import common as C
from fw import schema as SC
from fw.daily import DailyPack

ALLOWED_TOOLS = {"web_search", "web_fetch"}
TRUSTED_DOMAINS = (
    "cls.cn", "stcn.com", "cnstock.com", "cs.com.cn", "xinhuanet.com", "news.cn", "cnfin.com", "10jqka.com.cn",
    "sina.com.cn", "sina.cn", "finance.sina.com.cn", "eastmoney.com", "yicai.com", "21jingji.com", "caixin.com",
    "jiemian.com", "thepaper.cn", "chinafund.cn", "cnfol.com", "people.com.cn", "cctv.com", "gov.cn", "csrc.gov.cn",
    "pbc.gov.cn", "stats.gov.cn", "sse.com.cn", "szse.cn", "hkex.com.hk", "hkexnews.hk", "cninfo.com.cn",
    "qq.com", "163.com", "ifeng.com", "wallstreetcn.com", "reuters.com", "bloomberg.com", "ft.com", "wsj.com",
    "cnbc.com", "zqrb.cn", "nbd.com.cn", "chinanews.com.cn", "ce.cn",
)

SYSTEM_PROMPT = """你是一个只做联网检索的研究助手。
1. 只使用 web_search 与 web_fetch；禁止执行命令，禁止读写或列出本地文件。
2. 只引用检索到的内容，每条证据都要能对应到 sources 里的一条；查不到写「未检索到」，不推测。
3. 优先使用财联社、证券时报、新华财经、同花顺、新浪财经、东方财富、交易所和政府网站等来源；注明每个来源的发布日期。
4. 最终回答必须是一个纯 JSON 对象：不要 Markdown，不要 ``` 代码块，不要任何前后说明文字。
5. 字段名必须与 Schema 完全一致（英文）：question(字符串)、conclusion(字符串，200 字以内)、
   evidence(字符串数组，3~6 条，每条 80 字以内)、sources(数组，每项 {title, url, published}，published 用 YYYY-MM-DD)。不要加其他字段。
"""


# ---------------------------------------------------------------- 问题生成

def questions(trade_date, max_n=5) -> list[dict]:
    pack = DailyPack(trade_date)
    qs = []
    idx = (pack.read("market/indices.json") or {}).get("indices") or []
    prev = _prev_session(pack)
    breadth = pack.read("market/breadth.json") or {}
    sf = pack.read("market/sector_flow.json") or {}
    big = [i for i in idx if abs(C.to_float(i.get("pct")) or 0) >= 2.5 and i.get("name") in ("上证指数", "深证成指", "创业板指", "科创50", "恒生指数", "恒生科技")]
    hot = [s.get("name") for s in (sf.get("inflow") or [])[:3] if abs(C.to_float(s.get("pct")) or 0) >= 4]
    up_ratio = C.to_float(((breadth.get("breadth") or {}).get("up_ratio")))
    if big or hot or (up_ratio is not None and (up_ratio >= 85 or up_ratio <= 15)):
        what = "、".join(hot) if hot else "A股"
        qs.append({"id": "q1", "kind": "market_attribution", "window_days": 2,
                   "question": f"{prev}{what}{'板块' if hot else ''}大幅波动的主要原因是什么？"})
    th = (pack.read("compute/thesis_state.json") or {}).get("items") or {}
    for code, it in th.items():
        for p in it.get("premises") or []:
            if p.get("stale") and p.get("kind") in ("行业", "宏观", "公司") and p.get("query"):
                qs.append({"id": f"q{len(qs) + 1}", "kind": "premise", "code": code, "premise_id": p.get("id"),
                           "window_days": 14, "question": f"{p['query']}（截至 {trade_date} 的最新数据，注明日期）"})
    kw = ("暂停", "制裁", "管制", "立案", "调查", "停牌", "重大事项", "处罚", "爆炸", "事故", "退市")
    names = {c: it.get("name") for c, it in th.items()}
    for n in ((pack.read("news/news.json") or {}).get("flash") or [])[:30]:
        text = n if isinstance(n, str) else str(n.get("text") or n.get("content") or "")
        for c, nm in names.items():
            if nm and nm[:2] in text and any(k in text for k in kw):
                qs.append({"id": f"q{len(qs) + 1}", "kind": "event", "code": c, "window_days": 3,
                           "question": f"核实：{text[:80]}（{nm}，多来源确认）"})
                break
    return qs[:max_n]


def _prev_session(pack):
    ms = (pack.read("market/indices.json") or {}).get("market_status") or {}
    d = ms.get("a_last_quote_date") or ""
    return f"{d[:4]}年{int(d[4:6])}月{int(d[6:])}日" if len(d) == 8 else "上一交易日"


# ---------------------------------------------------------------- 校验

def check_sources(item: dict, trade_date: str, window_days: int) -> tuple[list, list]:
    ok, bad = [], []
    start = dt.date.fromisoformat(trade_date) - dt.timedelta(days=window_days + 3)  # 周末缓冲
    end = dt.date.fromisoformat(trade_date) + dt.timedelta(days=1)
    for s in item.get("sources") or []:
        host = (urlparse(s.get("url") or "").hostname or "").lower()
        trusted = any(host == d or host.endswith("." + d) for d in TRUSTED_DOMAINS)
        pub = None
        m = re.search(r"(\d{4})[-/年.](\d{1,2})[-/月.](\d{1,2})", str(s.get("published") or ""))
        if m:
            try:
                pub = dt.date(int(m[1]), int(m[2]), int(m[3]))
            except ValueError:
                pub = None
        tags = []
        if not trusted:
            tags.append("untrusted")
        if pub is None:
            tags.append("no_date")
        elif not (start <= pub <= end):
            tags.append("stale")
        (bad if tags else ok).append({**s, "tags": tags})
    return ok, bad


def audit_stream(lines) -> dict:
    tools, result = [], None
    for line in lines:
        try:
            e = json.loads(line)
        except (json.JSONDecodeError, TypeError):
            continue
        it = e.get("item") or {}
        if e.get("type") == "item.completed" and it.get("type") == "tool_call":
            c = it.get("toolCall") or {}
            tools.append({"name": c.get("name"), "input": json.dumps(c.get("input"), ensure_ascii=False)[:200]})
        if e.get("type") == "exec.completed":
            result = e.get("result") or {}
    bad = [t for t in tools if t["name"] not in ALLOWED_TOOLS]
    return {"tools": tools, "forbidden": bad, "result": result}


# ---------------------------------------------------------------- 执行

def _mcode_cmd(cfg, workdir, schema_path, sys_path, diag_dir, question):
    bin_ = os.path.expanduser(cfg.get("mcode_bin") or "~/.minimax-code/bin/mcode")
    cmd = [bin_, "exec", "--cwd", workdir, "--permission", "smart", "--timeout", cfg.get("timeout", "5m"),
           "--max-steps", str(cfg.get("max_steps", 12)), "--output-format", "stream-json",
           "--output-schema", schema_path, "--system-prompt-file", sys_path, "--diagnostics-dir", diag_dir, question]
    if cfg.get("run_as_user"):
        cmd = ["sudo", "-n", "-u", cfg["run_as_user"], "--"] + cmd
    return cmd


def run_one(q, trade_date, cfg, runner=None) -> dict:
    """runner(cmd, cwd, timeout) -> (returncode, stdout_lines)；测试时注入。"""
    work = tempfile.mkdtemp(prefix=f"fw_research_{C.compact_date(trade_date)}_")
    # 诊断目录：本问题的落盘目录（stream/stderr）；mcode 的 --diagnostics-dir 要求是不存在的新目录，每次尝试单独给一个子目录
    from fw.util import logroll
    diag = os.path.join(logroll.SYS_LOGS, C.norm_date(trade_date), "research", f"{q['id']}-{C.now().strftime('%H%M%S')}")
    os.makedirs(diag, exist_ok=True)
    schema_path = os.path.join(work, "schema.json")
    sys_path = os.path.join(work, "sysprompt.md")
    rs = SC.load("fw/research")
    with open(schema_path, "w", encoding="utf-8") as f:
        json.dump({k: v for k, v in rs.items() if not k.startswith("$") and k not in ("title", "description")}, f, ensure_ascii=False)
    with open(sys_path, "w", encoding="utf-8") as f:
        f.write(SYSTEM_PROMPT)
    stderr = {}

    def default_runner(cmd, cwd, timeout):
        p = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout)
        stderr["text"] = p.stderr or ""
        return p.returncode, p.stdout.splitlines()

    attempts = []
    try:
        for attempt in range(2):  # 结构化输出偶发失败时重试 1 次
            cmd = _mcode_cmd(cfg, work, schema_path, sys_path, os.path.join(diag, f"mcode_{attempt}"), q["question"])
            stderr.clear()
            try:
                rc, lines = (runner or default_runner)(cmd, work, 420)
            except (subprocess.TimeoutExpired, OSError) as e:
                attempts.append({"error": f"{type(e).__name__}: {e}"})
                continue
            au = audit_stream(lines)
            with open(os.path.join(diag, f"stream_{attempt}.jsonl"), "w", encoding="utf-8") as f:
                f.write("\n".join(lines))
            if stderr.get("text"):
                with open(os.path.join(diag, f"stderr_{attempt}.txt"), "w", encoding="utf-8") as f:
                    f.write(stderr["text"])
            r = au["result"] or {}
            attempts.append({"rc": rc, "status": r.get("status"), "error": r.get("error"), "tools": len(au["tools"]),
                             **({"stderr": stderr["text"].strip()[-300:]} if stderr.get("text") and not r else {})})
            if au["forbidden"]:
                return {**q, "status": "invalid", "error": f"出现非检索工具调用：{[t['name'] for t in au['forbidden']]}",
                        "tools": au["tools"], "attempts": attempts, "forbidden": True}
            if r.get("status") != "succeeded":
                err = json.dumps(r.get("error"), ensure_ascii=False) if r.get("error") else \
                    f"rc={rc}" + (f"：{stderr['text'].strip()[-200:]}" if stderr.get("text") else "")
                # 结构化输出偶发失败（STRUCTURED_OUTPUT_INVALID / "not valid JSON"）或非 0 退出且无结果：重试 1 次
                retryable = "STRUCTURED_OUTPUT_INVALID" in err or "not valid JSON" in err or not r
                if retryable and attempt == 0:
                    continue
                return {**q, "status": "failed", "error": err[:300], "tools": au["tools"], "attempts": attempts}
            out = r.get("output")
            if isinstance(out, str):
                try:
                    out = json.loads(out)
                except json.JSONDecodeError:
                    out = None
            errs = SC.errors(out, "fw/research") if isinstance(out, dict) else ["输出不是 JSON 对象"]
            if errs:
                if attempt == 0:
                    continue
                return {**q, "status": "failed", "error": "；".join(errs)[:300], "tools": au["tools"], "attempts": attempts}
            ok, bad = check_sources(out, trade_date, q.get("window_days", 3))
            usage = (r.get("usage") or {}).get("totalTokens")
            return {**q, "status": "ok" if ok else "no_trusted_source", "conclusion": out.get("conclusion"),
                    "evidence": out.get("evidence"), "sources_ok": ok, "sources_bad": bad, "tools": au["tools"],
                    "tokens": usage, "attempts": attempts}
        return {**q, "status": "failed", "error": "两次尝试均失败", "attempts": attempts}
    finally:
        shutil.rmtree(work, ignore_errors=True)


def research_digest(trade_date, job_run_id=None, runner=None) -> dict:
    cfg = C.system_config().get("research") or {}
    pack = DailyPack(trade_date, job_run_id)
    if not cfg.get("enabled", True):
        pack.mark("research", "skipped", note="research.enabled=false")
        return {"ok": True, "items": [], "note": "disabled"}
    bin_ = os.path.expanduser(cfg.get("mcode_bin") or "")
    if runner is None and not os.path.exists(bin_):
        pack.mark("research", "failed", note=f"找不到 mcode：{bin_}")
        return {"ok": False, "items": [], "error": f"找不到 mcode：{bin_}"}
    qs = questions(trade_date, int(cfg.get("max_questions", 5)))
    if not qs:
        pack.mark("research", "skipped", note="今日无需检索的问题")
        return {"ok": True, "items": []}
    items = [run_one(q, trade_date, cfg, runner) for q in qs]
    from fw.store import db, records
    with db.session() as conn:
        for it in items:
            path = None
            if it["status"] in ("ok", "no_trusted_source"):
                body = [f"# {it['question']}", "", f"**结论**：{it.get('conclusion')}", "", "## 证据"]
                body += [f"- {e}" for e in it.get("evidence") or []]
                body += ["", "## 合格来源"] + [f"- [{s.get('title')}]({s.get('url')})（{s.get('published')}）" for s in it.get("sources_ok") or []]
                if it.get("sources_bad"):
                    body += ["", "## 不合格来源（不得引用）"] + [f"- [{s.get('title')}]({s.get('url')})（{s.get('published')}；{','.join(s['tags'])}）"
                                                          for s in it["sources_bad"]]
                path = pack.write_md(f"research/{it['id']}.md", "\n".join(body),
                                     front={"question": it["question"], "kind": it["kind"], "status": it["status"],
                                            "sources_ok": len(it.get("sources_ok") or []), "sources_bad": len(it.get("sources_bad") or []),
                                            "tokens": it.get("tokens")}, register=False)
            records.save_research(conn, {"id": f"{C.compact_date(trade_date)}-{it['id']}", "trade_date": C.norm_date(trade_date),
                                         "kind": it["kind"], "question": it["question"], "status": it["status"],
                                         "path": C.relpath(path) if path else None,
                                         "sources_ok": len(it.get("sources_ok") or []), "sources_bad": len(it.get("sources_bad") or []),
                                         "tools_json": C.dumps(it.get("tools"), None), "tokens": it.get("tokens"),
                                         "error": it.get("error")})
    n_ok = sum(it["status"] == "ok" for it in items)
    forbidden = [it for it in items if it.get("forbidden")]
    pack.write_json("research/index.json", "eval_summary", {"date": C.norm_date(trade_date), "summary": [
        {k: it.get(k) for k in ("id", "kind", "question", "status", "error")} for it in items]},
        name="research", critical=False, status="ok" if n_ok == len(items) else ("partial" if n_ok else "failed"))
    if forbidden:
        from fw.agent import output
        output.alert("检索作业越权", f"{len(forbidden)} 个问题出现非检索工具调用，结果已作废", trade_date)
    return {"ok": n_ok > 0, "items": items, "n": len(items), "n_ok": n_ok}
