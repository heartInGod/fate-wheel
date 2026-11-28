"""决策上下文包（由 premarket_brief.py 演进）：读 compute/* 与数据包 → context_<task>.json（结构化）+ .md（进 prompt）。

七个区块（第 5.4 节）：运行信息/降级、大盘、账户与组合、持仓逐只、自选、复盘、硬约束摘要；
另加检索结果（research_digest）。每块带来源与 as_of。

evidence_index：模型在 decision.actions[].evidence 里可以引用的键（如 core.002558.below_ma20、
regime.market、trigger.<id>、research.q1）。校验器据此检查引用是否存在（防编造）。
"""
from __future__ import annotations

import datetime as dt
import os

from fw import common as C
from fw.daily import DailyPack

NEWS_N, NEWS_CHARS, ANN_N = 2, 90, 3
POLICY_N = 8
TOUCH_GAP = -2.0


def _n(v, nd=2):
    v = C.to_float(v)
    if v is None:
        return "-"
    return f"{v:,.{nd}f}".rstrip("0").rstrip(".") if nd else f"{v:,.0f}"


def _p(v, nd=2):
    v = C.to_float(v)
    return "-" if v is None else f"{v:+.{nd}f}%"


def _clip(s, n):
    s = " ".join(str(s or "").split())
    return s[:n] + ("…" if len(s) > n else "")


def _gap(v, price):
    v, price = C.to_float(v), C.to_float(price)
    return None if not v or not price else (v / price - 1) * 100


def _near(pairs, price, side, keep=2):
    price = C.to_float(price)
    if not price:
        return "-"
    vals = []
    for p in pairs or []:
        v = C.to_float(p[1] if isinstance(p, (list, tuple)) else p)
        if not v:
            continue
        if (side == "sup" and v <= price * 1.001) or (side == "res" and v >= price * 0.999):
            vals.append((p[0] if isinstance(p, (list, tuple)) else "", v))
    vals = sorted({round(v, 3): k for k, v in vals}.items(), reverse=(side == "sup"))[:keep]
    return "、".join(f"{k} {v:g}({_gap(v, price):+.1f}%)" for v, k in vals) or "-"


def _uniq_titles(items, skip=()):
    out, seen = [], set(skip)
    for a in items:
        t = (a.get("title") if isinstance(a, dict) else str(a)) or ""
        if t in seen:
            continue
        seen.add(t)
        out.append(a if isinstance(a, dict) else {"title": t})
    return out


def _experience():
    try:
        import experience_store as es
        path = es.current_path()
        with open(path, encoding="utf-8") as f:
            return C.relpath(path), f.read()
    except Exception:  # noqa: BLE001
        return None, ""


def _advice_history(code, trade_date, days=5):
    try:
        from fw.store import db, records
        since = (dt.date.fromisoformat(trade_date) - dt.timedelta(days=days * 2)).isoformat()
        with db.session() as conn:
            adv = records.advice_history(conn, code, since)
            ops = db.rows(conn, "SELECT trade_date, side, qty, price FROM operations WHERE code=? AND trade_date>=? ORDER BY trade_date",
                          (code, since))
        return adv[-6:], ops[-6:]
    except Exception:  # noqa: BLE001
        return [], []


def build(trade_date, task="premarket", slot=None, late=False, research=None, job_run_id=None) -> dict:
    from fw.collectors import assemble_snapshot, intraday_snapshot
    pack = DailyPack(trade_date, job_run_id)
    tag = (slot or "").replace(":", "")
    intraday = task == "intraday"
    snap = intraday_snapshot(trade_date, slot) if intraday else assemble_snapshot(trade_date)
    snap = snap or {}
    reg = pack.read(f"compute/regime_{tag}.json" if intraday else "compute/regime.json") or pack.read("compute/regime.json") or {}
    levels = pack.read("compute/levels.json") or {}
    core = pack.read("compute/core_state.json") or {}
    risk = pack.read("compute/risk_state.json") or {}
    thesis = (pack.read("compute/thesis_state.json") or {}).get("items") or {}
    evals = pack.read("compute/eval_summary.json") or {}
    trig = pack.read(f"compute/triggers_{tag}.json" if intraday else "compute/triggers_premarket.json") or {}
    from fw.compute import limits_map
    limits = limits_map(trade_date, slot if intraday else None)
    gate = pack.manifest().get("gate") or {}
    degraded = list(gate.get("degraded") or [])
    if research is not None and not research.get("ok", True):
        degraded.append("research(检索缺失)")
    ev = set()
    L, A = [], None
    A = L.append

    # ---------------- 1 运行信息
    mk = snap.get("market") or {}
    A(f"# 决策上下文（{task}{' ' + slot if slot else ''}，交易日 {trade_date}）")
    A("")
    A("## 1. 运行信息")
    A(f"- 数据时点：{snap.get('generated_at') or '-'}；最近行情日 {mk.get('a_last_quote_date') or '-'}；A股今日开市 {mk.get('a_open_today')}")
    if late:
        A("- ⚠ 本次运行晚于计划时间（延迟），已用最新数据重算")
    A("- 降级/缺失数据：" + ("、".join(degraded) if degraded else "无"))
    A("")

    # ---------------- 2 大盘
    A("## 2. 大盘")
    idx = "、".join(f"{i.get('name')} {_n(i.get('price'))}({_p(i.get('pct'))})" for i in snap.get("indices") or [])
    A(f"- 指数：{idx or '-'}")
    mr = reg.get("market_regime") or {}
    if mr:
        ev.add("regime.market")
        A(f"- [regime.market] 市场宽度分档：**{mr.get('label')}**（{mr.get('regime')}）" + (f"；闸门：{mr['gate']}" if mr.get("gate") else ""))
        for e in (mr.get("evidence") or [])[:6]:
            A(f"  - {e}")
    pu = reg.get("pulse") or {}
    if pu:
        ev.add("regime.pulse")
        A(f"- [regime.pulse] 国家队脉搏：{pu.get('label')}（{pu.get('level')}）：{'；'.join(pu.get('reasons') or []) or '-'}")
    au = reg.get("auto") or {}
    if au:
        ev.add("regime.auto")
        A(f"- [regime.auto] 动态阈值：{'生效' if au.get('enabled') else '未生效'}，档位 {au.get('regime_name') or '-'}（校准 {au.get('calibrated_at') or '-'}）")
    ext = ((snap.get("market_flow") or {}).get("external") or {})
    if ext:
        A("- 外盘：" + "、".join(f"{k}={v}" for k, v in ext.items() if v is not None and not isinstance(v, (dict, list)))[:300])
    sfi, sfo = snap.get("sector_flow_in") or [], snap.get("sector_flow_out") or []
    if sfi or sfo:
        A("- 板块资金：流入 " + "、".join(f"{s.get('name')}({_p(s.get('pct'))})" for s in sfi[:5])
          + "；流出 " + "、".join(f"{s.get('name')}({_p(s.get('pct'))})" for s in sfo[:5]))
    pn = snap.get("policy_news") or []
    if pn:
        ev.add("news.policy")
        A(f"- [news.policy] 政策/国家队快讯 {len(pn)} 条（前 {min(POLICY_N, len(pn))}）：")
        for x in pn[:POLICY_N]:
            A(f"  - {_clip(x if isinstance(x, str) else (x.get('time', '') + ' ' + str(x.get('text') or x.get('content') or '')), 140)}")
    A("")

    # ---------------- 3 账户与组合
    acc = snap.get("account") or {}
    summ = core.get("summary") or {}
    pr = risk.get("portfolio_risk") or {}
    pf = levels.get("portfolio") or {}
    ev.add("account")
    A("## 3. 账户与组合")
    A(f"- [account] 总资产 {_n(acc.get('total_assets'), 0)}（券商确认于 {acc.get('updated') or '-'}）| 现金 {_n(acc.get('cash_available'), 0)}"
      f" | 市值 {_n(acc.get('market_value'), 0)} | 仓位 {acc.get('position_ratio') or '-'}")
    A(f"- 两仓：{pf.get('note') or '-'}")
    A(f"- 长线仓市值 {_n(summ.get('core_value'), 0)} / 预算 {_n(summ.get('core_budget'), 0)}，余额 {_n(summ.get('core_room_left'), 0)}"
      f"；现金可用空间（扣现金底线）{_n(levels.get('cash_room_yuan'), 0)}")
    if pr:
        ev.add("risk.portfolio")
        lf, bl = pr.get("known_loss_frac"), (pr.get("limits") or {}).get("portfolio_loss_frac")
        A(f"- [risk.portfolio] 组合风险预算（**只提示、不裁剪**）：已知情景损失 {_n((lf or 0) * 100, 1)}% / 预算 {_n((bl or 0) * 100, 0)}%"
          + ("，**已超预算**" if lf is not None and bl and lf > bl else "")
          + (f"；提示：{'；'.join(pr.get('alerts') or [])}" if pr.get("alerts") else ""))
    A("")

    # ---------------- 4 持仓逐只
    A("## 4. 持仓逐只")
    lv = {str(x.get("code")): x for x in levels.get("levels") or []}
    cs = {c["code"]: c for c in core.get("items") or []}
    for p in snap.get("positions") or []:
        code = str(p.get("code"))
        price = C.to_float(p.get("price"))
        x = lv.get(code) or {}
        lim = limits.get(code) or {}
        name = p.get("position_name") or p.get("name")
        A(f"### {name} {code}｜{lim.get('sleeve') or x.get('sleeve') or '-'}")
        A(f"- 现价 {_n(price, 3)}（{_p(p.get('pct'))}）| 持仓 {_n(p.get('shares'), 0)} 可卖 {_n(p.get('available'), 0)}"
          + (f" | 成本 {_n(p.get('cost'), 3)} 浮盈亏 {_p(p.get('pnl_pct'), 1)}" if p.get("cost") else "")
          + (f" | 溢价 {_n(p.get('premium_pct'))}%" if p.get("premium_pct") is not None else ""))
        t = p.get("tech") or {}
        if t:
            ev.add(f"level.{code}")
            A(f"- [level.{code}] 支撑 {_near(x.get('supports'), price, 'sup')} ｜ 压力 {_near(x.get('resistances'), price, 'res')}"
              f" ｜ MA20 {_n(t.get('ma20'), 3)} MA60 {_n(t.get('ma60'), 3)} ｜ 5日 {_p(t.get('chg5_pct'), 1)}"
              + (f" ｜ ATR {_n(x.get('atr20_pct'))}%" if x.get("atr20_pct") else ""))
            th_ = x.get("thresholds") or {}
            if th_:
                A("  - 动态阈值：" + "，".join(f"{k} {_n(v)}" for k, v in th_.items()))
        ff = [f for f in p.get("fund_flow_5d") or [] if isinstance(f, dict)]
        if ff:
            ev.add(f"flow.{code}")
            A(f"- [flow.{code}] 近 5 日主力净额（万）：" + "、".join(f"{str(f.get('date'))[5:]} {_n((C.to_float(f.get('main_net')) or 0) / 1e4, 0)}" for f in ff[-5:]))
        mg = [m for m in p.get("margin_3d") or [] if isinstance(m, dict)]
        if mg:
            A(f"- 两融：" + "、".join(f"{str(m.get('date'))[5:]} 融资净买 {_n((C.to_float(m.get('rz_net') or m.get('rz_net_buy')) or 0) / 1e4, 0)}万" for m in mg[-3:]))
        c = cs.get(code)
        if c:
            ev.add(f"core.{code}")
            A(f"- [core.{code}] 长线状态：分区 {c.get('zone_name') or c.get('zone')}，目标 {_n(c.get('target'))}（空间 {_p(c.get('upside_pct'), 1)}）"
              f"，保本 {_n(c.get('breakeven'))}，仓位 {_n(c.get('weight_pct'), 1)}% / 目标 {_n(c.get('target_weight_pct'), 1)}%"
              f"，距目标 {_n(c.get('gap_to_target_yuan'), 0)} 元")
            for fl in c.get("flags") or []:
                ev.add(f"core.{code}.{fl['id']}")
                A(f"  - [core.{code}.{fl['id']}] {fl['detail']}")
            sl = c.get("system_lean") or {}
            if sl.get("direction") and sl["direction"] != "none":
                ev.add(f"core.{code}.system_lean")
                A(f"  - [core.{code}.system_lean] 系统规则倾向：{sl['direction']} {_n(sl.get('size'), 0)}（{_clip(sl.get('text'), 60)}）——仅供对照，不是指令")
        A(f"- 上限：可买 ≤ {_n(lim.get('max_buy_qty'), 0)}（{lim.get('max_buy_reason') or '-'}）｜ 可卖 ≤ {_n(lim.get('max_sell_qty'), 0)} ｜ 每手 {lim.get('lot') or 100}"
          + (f" ｜ 涨停 {_n(lim.get('limit_up'), 3)} 跌停 {_n(lim.get('limit_down'), 3)}" if lim.get("limit_up") else ""))
        adv = (lim.get("advisory") or {}).get("portfolio_risk") or {}
        if adv.get("over_budget") and (lim.get("max_buy_qty") or 0) > 0:
            cap = adv.get("capacity_qty")
            A("  - 提示（不裁剪）：组合风险超预算" + (f"，按风险容量可买约 {_n(cap, 0)}" if cap is not None else "，风险容量无法计算")
              + "；如仍买入须在 reason 说明理由")
        th_ = thesis.get(code) or {}
        prem = th_.get("premises") or []
        if prem:
            A("- 定位前提：")
            for q in prem:
                ev.add(f"thesis.{code}.{q.get('id')}")
                age = "从未核实" if q.get("age_days") is None else f"{q['age_days']}天前核实"
                A(f"  - [thesis.{code}.{q.get('id')}] {q.get('text')}｜{q.get('status')}｜{age}{'｜⏰待核实' if q.get('stale') else ''}")
        if th_.get("stance") or p.get("stance"):
            A(f"- 当前定位：{_clip(th_.get('stance') or p.get('stance'), 160)}")
        ann = _uniq_titles(p.get("announcements_new") or [])
        a3 = _uniq_titles(p.get("announcements_3d") or [], {a.get("title") for a in ann})
        if ann or a3:
            ev.add(f"ann.{code}")
            A(f"- [ann.{code}] 公告：" + ("新增 " + "；".join(_clip(a.get("title"), 60) for a in ann[:ANN_N]) if ann else "")
              + (("；近3日 " if ann else "近3日 ") + "；".join(_clip(a.get("title"), 50) for a in a3[:ANN_N]) if a3 else ""))
        ns = p.get("news") or []
        if ns:
            ev.add(f"news.{code}")
            A(f"- [news.{code}] 新闻：" + "；".join(_clip(n.get("title"), 44) for n in ns[:NEWS_N]))
        adv_h, ops = _advice_history(code, trade_date)
        if adv_h or ops:
            A("- 近期建议/成交：" + "；".join(f"{a['trade_date'][5:]} {a['action']} {_n(a.get('qty'), 0)}（{a['validation']}）" for a in adv_h)
              + ("｜成交 " + "；".join(f"{o['trade_date'][5:]} {'买' if o['side'] == 'buy' else '卖'} {_n(o['qty'], 0)}@{_n(o['price'], 3)}" for o in ops) if ops else ""))
        A("")

    # ---------------- 触发器（盘中为主；盘前为在途交易）
    trs = trig.get("triggers") or []
    if trs:
        A("## 触发器（规则观察，不是指令）")
        for t in trs:
            ev.add(f"trigger.{t['id']}")
            A(f"- [trigger.{t['id']}] {t.get('name')} {t['code']} {t.get('rule')}（{t.get('direction')}，{t.get('status')}）"
              f" 价 {_n(t.get('price'), 3)}" + (f" 区间 {t['zone']}" if t.get("zone") else "")
              + f"：{_clip('；'.join(t.get('evidence') or []), 220)}")
        A("")
    sup = trig.get("suppressed") or []
    if sup:
        A("- 被旧规则屏蔽的候选（供参考）：" + "；".join(f"{s.get('code')} {s.get('type')}({s.get('status')})" for s in sup[:8]))
        A("")

    # ---------------- 5 自选
    wl = levels.get("watch_levels") or []
    if wl and not intraday:
        near = []
        for w in wl:
            s = (w.get("supports") or [None])[0]
            g = _gap(s[1], w.get("price")) if s else None
            if g is not None and g > TOUCH_GAP:
                near.append((g, w))
        near.sort(key=lambda z: -z[0])
        A(f"## 5. 自选股（{len(wl)} 只，展开贴近支撑的 {len(near)} 只）")
        for g, w in near[:12]:
            ev.add(f"watch.{w['code']}")
            A(f"- [watch.{w['code']}] {w.get('name')} {w['code']} {_n(w.get('price'), 3)} | 支撑 {_near(w.get('supports'), w.get('price'), 'sup', 1)}"
              f" | 5日 {_p(w.get('chg5_pct'), 1)} | {_clip(w.get('focus'), 40)}")
        A("")

    # ---------------- 检索
    if research and research.get("items"):
        A("## 联网检索（research_digest，结论只能引用合格来源）")
        for it in research["items"]:
            if it.get("status") != "ok":
                A(f"- {it['id']} {_clip(it.get('question'), 60)}：检索缺失（{it.get('error') or it.get('status')}）")
                continue
            ev.add(f"research.{it['id']}")
            A(f"- [research.{it['id']}] {it.get('question')}")
            A(f"  - 结论：{_clip(it.get('conclusion'), 300)}")
            for s in it.get("sources_ok") or []:
                A(f"  - 来源：{_clip(s.get('title'), 50)}（{s.get('published') or '日期未知'}）{s.get('url')}")
        A("")

    # ---------------- 6 复盘
    if not intraday:
        A("## 6. 复盘与经验")
        if evals.get("date"):
            ev.add("eval")
            A(f"- [eval] 上一评估日 {evals['date']}：{_clip(C.dumps(evals.get('summary'), None), 600)}")
        p_, text = _experience()
        if text:
            ev.add("experience")
            A(f"- [experience] 经验文档（{p_}）：")
            A(_clip(text, 2500))
        A("")

    # ---------------- 7 硬约束
    A("## 7. 硬约束（超出会被校验器裁掉或拒绝）")
    A("- 买入数量 ≤ 该标的「可买」上限；卖出 ≤ 「可卖」（T+1 已推导）；数量为整手（688 每手 200）")
    A("- 价格区间不得超出涨跌停，离现价不超过 15%；t_pair 必须同时给 zone 与方向正确的 back_zone，数量相同")
    A("- 当天已发过建议的标的，若方向相反须写 override_reason")
    A("- 交易仓超预算时不得给交易仓买入（做T 除外）")
    A("- 组合风险预算只是提示：超预算的买入不裁剪，但须在 reason 说明为什么仍要买")
    A("- evidence 只能引用本文方括号里的键（如 core.002558.below_ma20、regime.market、trigger.<id>）")

    md = "\n".join(L).rstrip() + "\n"
    doc = {"task": task, "trade_date": pack.trade_date, "slot": slot,
           "run": {"degraded": degraded, "late": bool(late), "as_of": snap.get("generated_at")},
           "blocks": {"market": {"regime": mr.get("regime"), "pulse": pu.get("level")},
                      "account": acc, "core_summary": summ,
                      "positions": [str(p.get("code")) for p in snap.get("positions") or []],
                      "triggers": [t["id"] for t in trs],
                      "research": [it["id"] for it in (research or {}).get("items") or [] if it.get("status") == "ok"]},
           "limits": limits, "evidence_index": sorted(ev)}
    suffix = task if not intraday else f"intraday_{tag}"
    pack.write_json(f"compute/context_{suffix}.json", "decision_context", C.jsonable(doc), name=f"context_{suffix}", critical=False)
    path = pack.write_md(f"compute/context_{suffix}.md", md, front={"task": task, "slot": slot, "sha256": C.sha256_text(md)},
                         name=f"context_{suffix}_md")
    return {"json": f"compute/context_{suffix}.json", "md": C.relpath(path), "sha256": C.sha256_text(md),
            "chars": len(md), "degraded": degraded, "evidence_keys": len(ev)}


def load(trade_date, task="premarket", slot=None) -> tuple[dict, str]:
    pack = DailyPack(trade_date)
    suffix = task if task != "intraday" else f"intraday_{(slot or '').replace(':', '')}"
    return pack.read(f"compute/context_{suffix}.json") or {}, pack.read_md(f"compute/context_{suffix}.md")
