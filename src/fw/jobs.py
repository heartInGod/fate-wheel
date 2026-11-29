"""收盘 / 复盘 / 周报 / 维护作业的业务逻辑（普通函数，可脱离 Prefect 单独测试）。

影子期：evaluate.py、calibrate.py、core_value review 会写线上文件（data/report/eval、rules_auto.json、
core_auto.json），继续由旧任务执行，这里只做新系统自己的评估与复盘；切换（live）后由这里调用。
"""
from __future__ import annotations

import datetime as dt
import glob
import os
import subprocess
import sys

from fw import common as C
from fw.daily import DailyPack


def _main(args, timeout=1800):
    p = subprocess.run([sys.executable, os.path.join(C.ROOT, "main.py"), *args], cwd=C.ROOT, capture_output=True,
                       text=True, timeout=timeout)
    return p.returncode, (p.stdout or "")[-2000:], (p.stderr or "")[-2000:]


# ---------------------------------------------------------------- 收盘

def evaluate_advices(trade_date, slot="15:05") -> dict:
    """新系统建议的当日评估：区间是否触及、收盘相对区间的边际；按 vs_system 分组（替代旧「采纳/否决」口径）。"""
    from fw.collectors import intraday_snapshot
    from fw.store import db
    snap = intraday_snapshot(trade_date, slot) or {}
    px = {str(p.get("code")): p for p in snap.get("positions") or []}
    px.update({str(w.get("code")): w for w in snap.get("watchlist") or [] if str(w.get("code")) not in px})
    rows, groups = [], {}
    with db.session() as conn:
        advs = db.rows(conn, "SELECT a.*, d.task FROM advices a JOIN decisions d ON d.id=a.decision_id "
                             "WHERE a.trade_date=? AND a.validation!='rejected' AND a.action IN ('buy','sell','t_pair')",
                       (C.norm_date(trade_date),))
        for a in advs:
            p = px.get(a["code"]) or {}
            hi, lo, close = C.to_float(p.get("high")), C.to_float(p.get("low")), C.to_float(p.get("price"))
            if not (hi and lo and close and a["zone_lo"] and a["zone_hi"]):
                continue
            if a["action"] == "buy" or (a["action"] == "t_pair" and a["zone_hi"] < (a["back_lo"] or 0)):
                touched = lo <= a["zone_hi"]
                fill = min(a["zone_hi"], max(a["zone_lo"], lo)) if touched else None
                edge = (close / fill - 1) * 100 if fill else None
            else:
                touched = hi >= a["zone_lo"]
                fill = max(a["zone_lo"], min(a["zone_hi"], hi)) if touched else None
                edge = (fill / close - 1) * 100 if fill else None
            res = "na" if not touched else ("win" if edge and edge > 0 else "loss")
            conn.execute("INSERT OR REPLACE INTO evaluations(advice_id, eval_date, touched, fill_price, close_edge, result, detail) "
                         "VALUES (?,?,?,?,?,?,?)", (a["id"], C.norm_date(trade_date), int(touched), fill,
                                                    round(edge, 3) if edge is not None else None, res,
                                                    C.dumps({"high": hi, "low": lo, "close": close}, None)))
            g = groups.setdefault(a.get("vs_system") or "na", {"n": 0, "touched": 0, "win": 0})
            g["n"] += 1
            g["touched"] += int(touched)
            g["win"] += int(res == "win")
            rows.append({"code": a["code"], "action": a["action"], "touched": touched, "edge": edge, "result": res})
    DailyPack(trade_date).write_json("compute/eval_fw.json", "eval_summary", C.jsonable({"date": C.norm_date(trade_date),
                                                                                       "summary": {"groups": groups, "rows": rows}}),
                                     name="eval_fw", critical=False)
    return {"evaluated": len(rows), "groups": groups}


def _calib_summary(out: str) -> str:
    """calibrate 标准输出里「## 摘要（复盘消息用）」下面那一行。"""
    lines = (out or "").splitlines()
    for i, ln in enumerate(lines):
        if ln.strip().startswith("## 摘要"):
            for nxt in lines[i + 1:]:
                if nxt.strip():
                    return nxt.strip()
    return ""


def legacy_close(trade_date) -> dict:
    """live：规则引擎的收盘评估 → 动态阈值校准 → 刷新看板（main.py evaluate / calibrate / dashboard）。
    shadow：跳过（这三步会写 data/report/eval、rules_auto.json、看板数据）。"""
    if C.is_shadow():
        return {"skipped": "影子期不写 evaluate / calibrate / dashboard 产物"}
    d = C.compact_date(trade_date)
    res = {}
    rc, out, err = _main(["evaluate", "--quiet", "--date", d], timeout=900)
    res["evaluate"] = {"rc": rc, "tail": (out or err)[-500:]}
    if "非交易日" in (out or ""):
        res["calibrate"] = {"skipped": "非交易日"}
    else:
        rc2, out2, err2 = _main(["calibrate"], timeout=1800)
        res["calibrate"] = {"rc": rc2, "summary": _calib_summary(out2), "tail": "" if rc2 == 0 else (err2 or out2)[-500:]}
    rc3, out3, err3 = _main(["dashboard"], timeout=600)
    res["dashboard"] = {"rc": rc3, "tail": "" if rc3 == 0 else (err3 or out3)[-300:]}
    res["rc"] = max(int(v.get("rc") or 0) for v in res.values() if isinstance(v, dict))
    return res


def build_review_context(trade_date, task="review") -> dict:
    from fw.store import db, records
    pack = DailyPack(trade_date)
    d = C.norm_date(trade_date)
    L = [f"# 复盘上下文（{d}）", ""]
    ev = {"eval", "experience"}
    with db.session() as conn:
        decs = records.decisions_on(conn, d)
        evals = db.rows(conn, "SELECT e.*, a.code, a.name, a.action, a.vs_system FROM evaluations e JOIN advices a ON a.id=e.advice_id "
                              "WHERE e.eval_date=?", (d,))
        ops = db.rows(conn, "SELECT * FROM operations WHERE trade_date=?", (d,))
    L.append("## 今日决策")
    for dc in decs:
        L.append(f"- {dc['task']} {dc.get('slot') or ''}：{dc['status']}；{((dc.get('payload') or {}).get('market_view') or {}).get('summary', '')[:200]}")
        for a in dc["advices"]:
            if a["action"] in ("buy", "sell", "t_pair"):
                key = f"advice.{a['id']}"
                ev.add(key)
                L.append(f"  - [{key}] {a.get('name') or ''} {a['code']} {a['action']} {a.get('qty')} 区间 {a.get('zone_lo')}~{a.get('zone_hi')}"
                         f"（{a['validation']}，vs_system={a.get('vs_system')}）{(a.get('reason') or '')[:100]}")
    L.append("")
    L.append("## 新系统评估（区间是否触及、收盘边际）")
    L += [f"- {e.get('name') or ''} {e['code']} {e['action']} 触及={bool(e['touched'])} 边际={e.get('close_edge')}% 结果={e['result']}（{e.get('vs_system')}）"
          for e in evals] or ["- 无可评估建议"]
    L.append("")
    L.append("## 今日成交")
    L += [f"- {o['code']} {o['side']} {o['qty']:g}@{o.get('price')}" for o in ops] or ["- 无"]
    L.append("")
    files = sorted(glob.glob(os.path.join(C.ROOT, "data", "report", "eval", f"{C.compact_date(d)}*.md")))
    if files:
        with open(files[-1], encoding="utf-8") as f:
            L += ["## [eval] 旧评估报告", f.read()[:4000], ""]
    try:
        from fw.util import experience_store as es
        with open(es.current_path(), encoding="utf-8") as f:
            L += ["## [experience] 经验文档", f.read()[:5000], ""]
    except Exception:  # noqa: BLE001
        pass
    if task == "weekly":
        core = pack.read("compute/core_state.json") or {}
        L.append("## 长线状态（本周最后一次计算）")
        for c in core.get("items") or []:
            if c.get("held"):
                key = f"core.{c['code']}"
                ev.add(key)
                L.append(f"- [{key}] {c.get('name')} {c['code']} 分区 {c.get('zone_name')} 目标 {c.get('target')} 空间 {c.get('upside_pct')}%")
    md = "\n".join(L) + "\n"
    doc = {"task": task, "trade_date": d, "slot": None, "run": {"degraded": [], "late": False, "as_of": C.iso()},
           "blocks": {}, "limits": {}, "evidence_index": sorted(ev)}
    pack.write_json(f"compute/context_{task}.json", "decision_context", doc, name=f"context_{task}", critical=False)
    pack.write_md(f"compute/context_{task}.md", md, front={"task": task, "sha256": C.sha256_text(md)}, name=f"context_{task}_md")
    return {"chars": len(md), "decisions": len(decs), "evaluations": len(evals)}


def is_last_trading_day_of_week(trade_date) -> bool:
    d = dt.date.fromisoformat(C.norm_date(trade_date))
    if d.weekday() == 4:
        return True
    hol = C.load_json(os.path.join(C.CONFIG_DIR, "holidays.json"), {}) or {}
    days = set(hol.get("closed") or [])
    nxt = d + dt.timedelta(days=1)
    while nxt.weekday() < 5 and nxt.isoformat() in days:
        nxt += dt.timedelta(days=1)
    return nxt.weekday() >= 5


def legacy_core_review(trade_date) -> dict:
    if C.is_shadow():
        return {"skipped": "影子期由旧周五任务执行 core review"}
    rc, out, err = _main(["core", "review"], timeout=3600)
    return {"rc": rc, "tail": (out or err)[-500:]}


# ---------------------------------------------------------------- 维护

def maintenance(today=None) -> dict:
    from fw.store import db
    cfg = C.system_config()
    today = today or C.today_str()
    out = {}
    dest = os.path.join(C.ROOT, "data", "backup", f"fw-{C.compact_date(today)}.db")
    db.backup(dest)
    out["backup"] = C.relpath(dest)
    keep = int(cfg.get("backup_keep_days", 30))
    cut = (dt.date.fromisoformat(today) - dt.timedelta(days=keep)).strftime("%Y%m%d")
    removed = 0
    for f in glob.glob(os.path.join(C.ROOT, "data", "backup", "fw-*.db")):
        if os.path.basename(f)[3:11] < cut:
            os.remove(f)
            removed += 1
    out["backup_removed"] = removed
    try:
        from fw.util import logroll
        out["logs_removed"] = logroll.cleanup()
    except Exception as e:  # noqa: BLE001
        out["logs_removed"] = f"失败：{e}"
    # 每日数据包保留 90 天（intraday 快照体积最大）
    droot = C.abspath(cfg["daily_dir"])
    cut90 = (dt.date.fromisoformat(today) - dt.timedelta(days=90)).isoformat()
    n = 0
    for d in glob.glob(os.path.join(droot, "????-??-??")):
        if os.path.basename(d) < cut90:
            import shutil
            shutil.rmtree(d, ignore_errors=True)
            n += 1
    out["daily_removed"] = n
    out["schema_selfcheck"] = schema_selfcheck(today)
    return out


def schema_selfcheck(trade_date) -> dict:
    from fw import schema as SC
    pack = DailyPack(trade_date)
    bad = []
    for name, e in pack.manifest()["datasets"].items():
        if not e.get("schema") or not e.get("path"):
            continue
        env = pack.read(e["path"], envelope=True)
        if env is None:
            bad.append(f"{name}: 文件缺失")
            continue
        errs = SC.errors(env, "fw/envelope") + (SC.errors(env.get("data"), env["schema"]) if SC.exists(env["schema"]) else [])
        if errs:
            bad.append(f"{name}: {errs[0]}")
        if C.sha256_file(pack.path(e["path"])) != e.get("sha256"):
            bad.append(f"{name}: sha256 与 manifest 不一致")
    return {"checked": len(pack.manifest()["datasets"]), "bad": bad}
