"""周度选股的 LLM 阶段（watchlist_selection_design.md 第 5 节）。

1. screen   全部候选按批（一行一只）给模型，模型选出要下钻的（decision=drill，可附 watch）；没列出的视为初筛未选。
2. drill    系统为选中的标的取资金流 / 两融 / 公告 / 资料，重建完整信号卡。
3. verdict  按批给完整信号卡，逐只给 selection_verdict（select / watch / reject，含 sleeve、兑现周期、预期收益、首批区间、计划种子）；
            可 request / analyze；校验：覆盖本批、select 的字段完整、证据键存在。
4. final    模型看全部 select / watch 结论 + 两仓额度 + 现有持仓，按 1:1 分别定两仓名单（合计 watch_size 只）。
5. write    整体替换 fw.db 自选股表 + history/<日>.json + 执行计划（planning）+ 业务日志 + 通知。
任一 LLM 阶段失败：不替换名单（保留旧名单），发告警。
"""
from __future__ import annotations

import math
import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

from fw import common as C
from fw import selection as SEL
from fw import selection_themes as TH
from fw.agent import output as OUT
from fw.agent.tasks import _client, _limits, _llm_rec, build_system, transcript_path
from fw.llm import config as LC
from fw.llm.functions import FunctionRunner
from fw.llm.loop import run_decision_loop
from fw.signals import render as SR

SLEEVE_NAME = {"core": "长线仓", "trade": "短线仓"}


@dataclass
class VR:
    accepted: bool = True
    feedback: list = field(default_factory=list)
    counts: dict = field(default_factory=dict)


class SelectionFailed(RuntimeError):
    pass


def _shared_md(trade_date, select_date, sleeves, sector, n_total, theme_ctx=None) -> str:
    from fw.daily import DailyPack
    reg = DailyPack(trade_date).read("compute/regime.json") or {}
    mr = reg.get("market_regime") or {}
    top = sorted(sector.get("rank", {}).items(), key=lambda x: x[1])[:10]
    L = [f"# 周度选股（选股日 {select_date}，业务日期 {trade_date}，候选 {n_total} 只）", "",
         "## 市场", f"- 市场宽度：{mr.get('label') or '接口不可用'}；" + "；".join((mr.get("evidence") or [])[:3]),
         "- 本周行业中位涨幅前 10：" + "、".join(f"{k}({sector['median'].get(k)}%)" for k, _ in top), ""]
    L += TH.context_md(theme_ctx)
    L.append("## 两仓额度（1:1）")
    for k in ("core", "trade"):
        s = sleeves.get(k) or {}
        L.append(f"- [sleeve.{k}] {SLEEVE_NAME[k]}：预算 {s.get('budget_yuan')} 元，市值 {s.get('value_yuan')}，余额 {s.get('room_yuan')}")
    return "\n".join(L) + "\n"


def _rules_md(c) -> str:
    sel = c.get("selection") or {}
    return ("\n## 规则\n"
            "- 选股思路看近 3–6 个月的变化，四类线索：强势行业里的优质股、超跌的优质股、可能出现新情绪的股票（低位放量启动）、"
            "可能有新利好政策的股票；候选的「线索」是系统按规则打的标签，只是入口，值不值得选由你判断\n"
            f"- 观察池尽量覆盖四类线索（候选足够时每类至少 {sel.get('min_per_theme', 2)} 只），不要只靠一类；不以外部名单（如社保持仓）为来源\n"
            "- 强势行业要看「分行业资金」确认：所属方向近 5 日加速 / 持续流入的可信度高；行业涨着但资金由入转出或持续流出的，"
            "当作资金不跟随，长线慎选、短线只留量价最好的；新浪行业名与东财二级行业不是一套，按方向对应，资金段缺失时写明「接口不可用」\n"
            f"- 观察池共 {sel.get('watch_size', 20)} 只，长线 / 短线默认各 {(sel.get('sleeve_slots') or {}).get('core', 10)} 只（资金 1:1），每仓至少 {sel.get('min_per_sleeve', 5)} 只\n"
            "- 短线仓 trade：3 个月内兑现（horizon_months ≤ 3），低位启动、放量、资金转向、板块启动；位置过滤是前提，高位追涨是反面样本\n"
            "- 长线仓 core：6–12 个月兑现（horizon_months 6–12），要有持续驱动（行业景气、业绩、政策、订单）并能给出目标区间\n"
            "- 无估值锚的高波动标的只能进短线仓，并在 risk_flags 写明；同一行业 / 风格不要过度集中\n"
            "- evidence 只能引用方括号里的键（sig.<code>.weekly_return 等、sleeve.core / sleeve.trade、analysis.<code>.<lens>）\n")


def _run(client, task, trade_date, system, md, validate, tcfg, tpath, terminal, meta, on_analyze=None, revisions=2):
    runner = FunctionRunner("premarket", {"trade_date": trade_date, "slot": None})
    return run_decision_loop(client=client, system=system, context_md=md, runner=runner, validate=validate,
                             limits=_limits(tcfg, revisions=revisions), transcript_path=tpath, terminal=terminal, meta=meta,
                             on_analyze=on_analyze)


def _system(stage, trade_date):
    from fw.agent.tasks import _prompt
    runner = FunctionRunner("premarket", {"trade_date": trade_date, "slot": None})
    head = _prompt("select_system").replace("{{FUNCTIONS}}", runner.catalog())
    return head + "\n\n" + _prompt(stage).replace("{{TRADE_DATE}}", trade_date).replace("{{CONTEXT_NOTE}}", "上下文在第一条用户消息里。")


# ================================================================ 1 初筛

def screen(client_factory, trade_date, select_date, sig, shared, c, run_id, llm_rows) -> tuple[list, list]:
    sel = c.get("selection") or {}
    codes = sorted(sig["cards"], key=lambda k: sig["cards"][k]["code"])
    bs = max(20, int(sel.get("screen_batch", 150)))
    batches = [codes[i:i + bs] for i in range(0, len(codes), bs)]
    cap_total = int(sel.get("max_drill", 120))
    tcfg = LC.task_cfg("select_screen")

    def one(ib):
        i, bc = ib
        k = max(3, math.ceil(cap_total * len(bc) / max(len(codes), 1)))
        md = (shared + _rules_md(c) + f"\n## 本批候选（{len(bc)} 只，本批最多下钻 {k} 只）\n"
              + "\n".join(f"- {SEL.one_line(sig['cards'][x])}" for x in bc) + "\n")

        def validate(turn):
            vs = turn.get("verdicts") or []
            fb = []
            bad = [v["code"] for v in vs if v["code"] not in bc]
            if bad:
                fb.append(f"不属于本批：{'、'.join(bad[:10])}")
            if any(v["decision"] not in ("drill", "watch") for v in vs):
                fb.append("初筛只写 drill（下钻）或 watch（暂不下钻但值得留意）；没列出的视为未选")
            nd = sum(v["decision"] == "drill" for v in vs)
            if nd > k:
                fb.append(f"本批最多下钻 {k} 只，你选了 {nd} 只")
            return VR(not fb, fb, {"drill": nd})
        cl = client_factory()
        tpath = transcript_path(trade_date, run_id, f"-screen{i + 1:02d}")
        res = _run(cl, "select_screen", trade_date, _system("select_screen", trade_date), md, validate, tcfg, tpath,
                   ("selection",), {"task": "select_screen", "batch": i + 1, "n": len(bc), "trade_date": trade_date})
        return res, cl, tpath
    conc = max(1, int(sel.get("llm_concurrency", 4)))
    with ThreadPoolExecutor(max_workers=min(conc, len(batches) or 1)) as ex:
        outs = list(ex.map(one, enumerate(batches)))
    drill, watch, failed = [], [], 0
    for res, cl, tpath in outs:
        llm_rows.append(_llm_rec(run_id, "select_screen", trade_date, cl, res, "select_screen", tpath))
        if not res.decision:
            failed += 1
            continue
        for v in res.decision.get("verdicts") or []:
            (drill if v["decision"] == "drill" else watch).append(v)
    if failed == len(outs):
        raise SelectionFailed(f"初筛 {failed} 批全部失败")
    return drill, watch


# ================================================================ 3 逐只结论

def _sel_validator(codes, evidence, caps):
    def validate(turn):
        vs = turn.get("verdicts") or []
        got = [v["code"] for v in vs]
        fb = []
        miss = [x for x in codes if x not in got]
        extra = [x for x in got if x not in codes]
        if miss:
            fb.append(f"缺少结论：{'、'.join(miss)}")
        if extra:
            fb.append(f"不属于本批：{'、'.join(extra)}")
        for v in vs:
            if v["decision"] == "drill":
                fb.append(f"{v['code']}：本阶段只写 select / watch / reject")
            if v["decision"] != "select":
                continue
            need = [k for k in ("sleeve", "horizon_months", "expected_return_pct", "entry_zone", "confidence") if v.get(k) in (None, [])]
            if need:
                fb.append(f"{v['code']} select 缺少 {'、'.join(need)}")
                continue
            hm = v["horizon_months"]
            if v["sleeve"] == "trade" and hm > 3:
                fb.append(f"{v['code']} 短线仓兑现周期必须 ≤ 3 个月（现 {hm}）")
            if v["sleeve"] == "core" and hm < 6:
                fb.append(f"{v['code']} 长线仓兑现周期必须 6–12 个月（现 {hm}）")
            seed = v.get("plan_seed") or {}
            cap = caps.get(v["sleeve"])
            if seed.get("target_position_yuan") and cap and seed["target_position_yuan"] > cap * 1.0001:
                fb.append(f"{v['code']} 目标仓位 {seed['target_position_yuan']} 超过单只上限 {round(cap)}")
            bad = [e for e in v.get("evidence") or [] if not any(str(e).split("=")[0].strip() == k or str(e).startswith(k + ".") or k.startswith(str(e) + ".") for k in evidence)]
            if bad:
                fb.append(f"{v['code']} 证据键不存在：{'、'.join(map(str, bad[:3]))}")
        return VR(not fb, fb, {"select": sum(v["decision"] == "select" for v in vs)})
    return validate


def verdicts(client_factory, trade_date, sig, shared, c, codes, caps, run_id, llm_rows):
    from fw.agent.analyzers import Analyzer
    sel = c.get("selection") or {}
    bs = max(1, int(sel.get("verdict_batch", 15)))
    batches = [codes[i:i + bs] for i in range(0, len(codes), bs)]
    tcfg = LC.task_cfg("select_verdict")
    cards = {"market": [], "securities": {k: list(sig["cards"][k]["lenses"].values()) for k in codes}}
    an = Analyzer(client_factory(), trade_date, cards, int(tcfg.get("analyze_max", 12)))
    base_ev = {"sleeve.core", "sleeve.trade"}

    def block(code):
        cc = sig["cards"][code]
        L = [f"### {cc['name']} {code}｜{cc.get('industry') or '-'}｜现价 {cc['metrics'].get('close')}（{cc['metrics'].get('date')}）"]
        L += SR.cards_md(list(cc["lenses"].values()))
        return "\n".join(L)

    def one(ib):
        i, bc = ib
        ev = base_ev | {k for x in bc for k in sig["cards"][x]["evidences"]}
        md = shared + _rules_md(c) + f"\n## 本批候选（{len(bc)} 只）\n\n" + "\n\n".join(block(x) for x in bc) + "\n"
        cl = client_factory()
        tpath = transcript_path(trade_date, run_id, f"-select{i + 1:02d}")
        res = _run(cl, "select_verdict", trade_date, _system("select_verdict", trade_date), md,
                   lambda t: _sel_validator(bc, ev | an.keys, caps)(t), tcfg, tpath, ("selection",),
                   {"task": "select_verdict", "batch": bc, "trade_date": trade_date}, on_analyze=an)
        return bc, res, cl, tpath
    conc = max(1, int(sel.get("llm_concurrency", 4)))
    with ThreadPoolExecutor(max_workers=min(conc, len(batches) or 1)) as ex:
        outs = list(ex.map(one, enumerate(batches)))
    out = {}
    for bc, res, cl, tpath in outs:
        llm_rows.append(_llm_rec(run_id, "select_verdict", trade_date, cl, res, "select_verdict", tpath))
        for v in (res.decision or {}).get("verdicts") or []:
            if v["code"] in bc:
                out[v["code"]] = v
    if an.usage["calls"]:
        llm_rows.append(_llm_rec(run_id, "select_verdict", trade_date, an.client, an.usage, "analyze"))
    return out, an


# ================================================================ 4 定稿

def final(client, trade_date, shared, c, vs: dict, sig, positions, run_id, llm_rows) -> dict:
    sel = c.get("selection") or {}
    size = int(sel.get("watch_size", 20))
    mn = int(sel.get("min_per_sleeve", 5))
    pool = {k: v for k, v in vs.items() if v["decision"] in ("select", "watch")}
    sel_n = {s: sum(1 for v in pool.values() if v["decision"] == "select" and v.get("sleeve") == s) for s in ("core", "trade")}
    want = min(size, len(pool))
    L = [shared, _rules_md(c), "## 现有持仓（不进观察池，仅用于避免风格集中）"]
    L += [f"- {p.get('position_name') or p.get('name')} {p.get('code')}" for p in positions] or ["- 无"]
    L.append(f"\n## 逐只结论（select {sum(sel_n.values())} 只：长线 {sel_n['core']} / 短线 {sel_n['trade']}；watch {len(pool) - sum(sel_n.values())} 只）")
    for k, v in sorted(pool.items(), key=lambda kv: (kv[1]["decision"] != "select", kv[1].get("sleeve") or "", kv[0])):
        cc = sig["cards"].get(k) or {}
        th = "、".join(TH.THEMES[t] for t in cc.get("themes") or []) or "无"
        L.append(f"- {cc.get('name') or v.get('name')} {k}｜{cc.get('industry') or '-'}｜线索 {th}｜{v['decision']} {SLEEVE_NAME.get(v.get('sleeve'), '-')}"
                 f" {v.get('horizon_months') or '-'} 个月 预期 {v.get('expected_return_pct')}%｜区间 {v.get('entry_zone')}｜置信 {v.get('confidence')}"
                 f"｜{v['reason']}" + (f"｜风险：{'；'.join(v['risk_flags'])}" if v.get("risk_flags") else ""))
    md = "\n".join(L) + f"\n\n## 要求\n- 两仓合计定 {want} 只（core 与 trade 各自按优先级排序），每仓至少 {min(mn, want // 2)} 只（候选不足时尽量）\n"

    def validate(f):
        fb = []
        picks = [(s, p["code"]) for s in ("core", "trade") for p in f.get(s) or []]
        codes = [x for _, x in picks]
        dup = sorted({x for x in codes if codes.count(x) > 1})
        if dup:
            fb.append(f"重复：{'、'.join(dup)}")
        bad = [x for x in codes if x not in pool]
        if bad:
            fb.append(f"不在 select / watch 结论里：{'、'.join(bad)}")
        mism = [x for s, x in picks if x in pool and pool[x]["decision"] == "select" and pool[x].get("sleeve") not in (None, s)]
        if mism:
            fb.append(f"放进了与逐只结论不同的仓：{'、'.join(mism)}（保持逐只结论的 sleeve）")
        if len(set(codes)) != want:
            fb.append(f"合计应为 {want} 只，现 {len(set(codes))} 只")
        for s in ("core", "trade"):
            avail = sum(1 for v in pool.values() if (v.get("sleeve") or s) == s)
            need = min(mn, want // 2, avail)
            if len(f.get(s) or []) < need:
                fb.append(f"{SLEEVE_NAME[s]}至少 {need} 只")
        return VR(not fb, fb, {"n": len(codes)})
    tcfg = LC.task_cfg("select_final")
    tpath = transcript_path(trade_date, run_id, "-final")
    res = _run(client, "select_final", trade_date, _system("select_final", trade_date), md, validate, tcfg, tpath, ("final",),
               {"task": "select_final", "trade_date": trade_date}, revisions=3)
    llm_rows.append(_llm_rec(run_id, "select_final", trade_date, client, res, "select_final", tpath))
    if not res.decision or (res.validation and not res.validation.accepted):
        raise SelectionFailed(f"定稿失败：{res.error or '；'.join((res.validation.feedback if res.validation else [])[:3])}")
    return res.decision


# ================================================================ 入口

def run_selection(select_date, trade_date, *, run_id, job_run_id=None, client=None, codes=None, write=True, notify=True,
                  uni=None, sig=None) -> dict:
    """完整一次周度选股。codes：只在给定代码里选（回放 / 测试）。write=False：只算不落名单 / 计划。
    uni / sig：flow 里前两个 task 已算好的候选池与信号卡（不传则在这里算）。"""
    from fw import plans as PL
    from fw.compute import apply_sleeve_rooms
    from fw.daily import DailyPack
    from fw.engine import signal_store as st
    from fw.store import db, ledger
    from fw.store import watchlist as SW
    from fw.sources import watchlist as wl
    c = SEL.cfg()
    sel = c.get("selection") or {}
    client, factory = _client(LC.task_cfg("select_verdict")["model_ref"], client)
    if client is not None and factory() is client:
        c = {**c, "selection": {**sel, "llm_concurrency": 1}}
    llm_rows = []
    uni = uni or SEL.build_universe(trade_date, job_run_id, codes)
    if uni.get("stale"):
        OUT.alert("选股候选池使用旧快照", "；".join(uni.get("errors") or [])[:300], trade_date, dedup_key=f"select-stale-{select_date}")
    sig = sig or SEL.compute_signals(trade_date, uni, job_run_id)
    if not sig["cards"]:
        raise SelectionFailed("候选池为空（全市场接口或日 K 不可用）")
    pack = DailyPack(trade_date, job_run_id)
    acc = ledger.account_row()
    ta = C.to_float(acc.get("total_assets"))
    params = st.load_params()
    sleeves = pack.read("compute/sleeves.json") or {}
    if not sleeves:
        lim = {h["code"]: {"code": h["code"], "held": True, "shares": h.get("shares"), "price": h.get("cost"), "sleeve": "trade"}
               for h in ledger.holdings_rows(derive=False)}
        sleeves = apply_sleeve_rooms(lim, {"account": acc}, (PL.load() or {}).get("plans") or {}, params)
    slots = sel.get("sleeve_slots") or {"core": 10, "trade": 10}
    pos_cap = ((params.get("auto") or {}).get("sizing") or {}).get("position_cap", 0.2) * (ta or 0)
    caps = {s: min(pos_cap, (sleeves.get(s) or {}).get("budget_yuan") or 0) for s in ("core", "trade")}
    shared = _shared_md(trade_date, select_date, sleeves, sig["sector"], len(sig["cards"]), sig.get("theme_ctx"))
    drill_v, watch_v = screen(factory, trade_date, select_date, sig, shared, c, run_id, llm_rows)
    dcodes = [v["code"] for v in drill_v]
    derr = SEL.drill(trade_date, dcodes, sig, uni) if dcodes else {}
    SEL.save_cards(trade_date, sig, job_run_id)
    vs, an = verdicts(factory, trade_date, sig, shared, c, dcodes, caps, run_id, llm_rows) if dcodes else ({}, None)
    if not vs:
        raise SelectionFailed("逐只结论阶段没有产出")
    positions = ledger.holdings_rows(derive=False)
    fin = final(client, trade_date, shared, c, vs, sig, positions, run_id, llm_rows)

    # ---- 落盘
    old = {w["code"]: w for w in wl.watchlist()}
    rows, picks = [], []
    for s in ("core", "trade"):
        for rank, p in enumerate(fin.get(s) or [], 1):
            v = vs[p["code"]]
            cc = sig["cards"].get(p["code"]) or {}
            focus = (f"{SLEEVE_NAME[s]} {v.get('horizon_months') or '-'}个月 预期{v.get('expected_return_pct')}%"
                     f"｜区间 {v.get('entry_zone')}｜{p['reason']}" + (f"｜风险：{'；'.join(v.get('risk_flags') or [])}" if v.get("risk_flags") else ""))
            rows.append({"code": p["code"], "name": cc.get("name") or v.get("name"), "industry": cc.get("industry"),
                         "added": (old.get(p["code"]) or {}).get("added") or select_date,
                         "source": f"weekly-select-{C.compact_date(select_date)}", "focus": focus})
            picks.append({"code": p["code"], "name": cc.get("name"), "sleeve": s, "rank": rank, "reason": p["reason"],
                          "verdict": v})
    # 手工加入的自选股（fw store watch add）不参与整体替换，原样留在名单末尾
    picked = {r["code"] for r in rows}
    rows += [w for k, w in old.items() if w.get("source") == ledger.MANUAL_SOURCE and k not in picked]
    removed = [{"code": k, "name": w.get("name"), "reason": "本周未入选"} for k, w in old.items() if k not in {r["code"] for r in rows}]
    tot = {k: sum((r.get(k) or 0) for r in llm_rows) for k in ("input_tokens", "output_tokens", "cache_read_tokens", "latency_ms", "cost_usd")}
    hist = {"select_date": select_date, "trade_date": trade_date,
            "universe": {"source": uni["source"], "stale": uni["stale"], "count": uni["count"], "screened": len(uni["rows"]),
                         "kline": sig["kline"]},
            "candidates": len(sig["cards"]), "drilled": len(dcodes),
            "themes": {"counts": (sig.get("theme_ctx") or {}).get("counts"),
                       "strong_industries": ((sig.get("theme_ctx") or {}).get("trends") or {}).get("strong"),
                       "errors": (sig.get("theme_ctx") or {}).get("errors")},
            "verdicts": [{"code": k, **v} for k, v in vs.items()],
            "selected": picks, "removed": removed,
            "kept_out": [{"code": v["code"], "reason": v["reason"]} for v in watch_v][:200],
            "sleeves": {s: {**(sleeves.get(s) or {}), "slots": len(fin.get(s) or []), "per_stock_cap_yuan": round(caps[s])} for s in ("core", "trade")},
            "summary": fin.get("summary"), "llm": {**tot, "calls": len(llm_rows), "drill_errors": len(derr),
                                                  "analyze": an.calls if an else 0}}
    out = {"select_date": select_date, "trade_date": trade_date, "candidates": len(sig["cards"]), "drilled": len(dcodes),
           "selected": {s: [p["code"] for p in picks if p["sleeve"] == s] for s in ("core", "trade")}, "written": None}
    with db.session() as conn:
        from fw.store import records
        for r in llm_rows:
            records.save_llm_call(conn, {**r, "task": "selection"})
        conn.execute("DELETE FROM selection_verdicts WHERE select_date=?", (select_date,))
        chosen = {p["code"] for p in picks}
        for k, v in vs.items():
            conn.execute("INSERT INTO selection_verdicts(id, select_date, trade_date, code, decision, sleeve, payload, final, created_at) "
                         "VALUES (?,?,?,?,?,?,?,?,?)", (f"{C.compact_date(select_date)}-{k}", select_date, trade_date, k, v["decision"],
                                                          v.get("sleeve"), C.dumps(v, None), int(k in chosen), C.iso()))
    if write:
        out["written"] = SW.write_watchlist(rows, hist)
        doc = PL.load()
        audit = []
        for p in picks:
            _, a = PL.create_from_selection(doc, {**p["verdict"], "name": p["name"], "sleeve": p["sleeve"]}, select_date, caps[p["sleeve"]])
            audit.append(a)
        PL.save(doc, audit, by=f"select:{select_date}")
        OUT.append_log(trade_date, _log_md(select_date, hist, fin))
        if notify:
            text = (f"【周度选股 {select_date[5:]}】候选 {len(sig['cards'])} 只，下钻 {len(dcodes)} 只，入选 {len(picks)} 只\n"
                    + "\n".join(f"{SLEEVE_NAME[s]}：" + "、".join(f"{p['name']}({p['code']})" for p in picks if p["sleeve"] == s) for s in ("core", "trade"))
                    + (f"\n{fin.get('summary')[:200]}" if fin.get("summary") else "") + "\n仅供参考，不构成投资建议")
            out["notify"] = OUT.notify("review", text, f"select-{select_date}", None)
    else:
        out["history"] = hist
    return out


def _log_md(select_date, hist, fin) -> str:
    L = [f"\n## 周度选股（{select_date}，业务日期 {hist['trade_date']}）", "",
         f"- 候选池：{hist['universe']['source']}{'（旧快照）' if hist['universe']['stale'] else ''}，全市场 {hist['universe']['count']} 只 → 过滤后 {hist['candidates']} 只 → 下钻 {hist['drilled']} 只",
         f"- 结论：{fin.get('summary') or '-'}"]
    th = hist.get("themes") or {}
    if th.get("counts"):
        L.insert(-1, "- 选股线索命中：" + "，".join(f"{TH.THEMES[k]} {th['counts'].get(k, 0)}" for k in TH.THEMES)
                 + f"；强势行业：{'、'.join(th.get('strong_industries') or []) or '无'}"
                 + (f"；数据缺口：{'；'.join(th['errors'])}" if th.get("errors") else ""))
    for s in ("core", "trade"):
        L.append(f"- {SLEEVE_NAME[s]}：" + "；".join(f"{p['rank']}. {p['name']} {p['code']}（{p['verdict'].get('horizon_months')}个月，预期 {p['verdict'].get('expected_return_pct')}%）{p['reason'][:60]}"
                                                for p in hist["selected"] if p["sleeve"] == s))
    if hist["removed"]:
        L.append("- 移出：" + "、".join(f"{r.get('name') or r['code']}" for r in hist["removed"][:40]))
    if fin.get("log_markdown"):
        L += ["", fin["log_markdown"].strip()]
    L.append(f"- 模型：{hist['llm']['calls']} 次调用，token 入 {hist['llm']['input_tokens']} 出 {hist['llm']['output_tokens']}")
    return "\n".join(L) + "\n"
