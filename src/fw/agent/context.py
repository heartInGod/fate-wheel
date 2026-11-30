"""决策上下文包（v0.2 分层）：信号卡 + 永远完整的账户 / 持仓 / 上限 / 执行计划 / 硬约束。

产物 compute/context_<task>.json（结构化，含分块 Markdown）+ compute/context_<task>.md（全部分块拼接，留档与 sha）：
  blocks.market_md       大盘信号卡（所有逐股调用共享的前缀，可被 prompt cache 摊薄）
  blocks.account_md      账户、两仓额度（1:1）、组合风险
  blocks.stocks          code → 该股完整块（持仓事实、上限、执行计划、开盘结论、近期建议、信号卡）
  blocks.extras_md       检索、复盘评估、经验文档（盘前）
  blocks.constraints_md  硬约束摘要
信号卡按三档压缩（unchanged / brief / full），压缩只降 token、不替模型判断；账户、上限、计划、约束不压缩。

evidence_index：模型可在 evidence 里引用的键（sig.<code>.<lens>、core.<code>.<flag>、thesis.<code>.<P>、
trigger.<id>、plan.<code>.<批次>、research.q1 …）；逐股阶段的 analyze 结果另加 analysis.<code>.<lens>。
"""
from __future__ import annotations

import datetime as dt
import os

from fw import common as C
from fw.daily import DailyPack

ROLE = {"held": "持仓", "watch": "观察池", "candidate": "长线候选"}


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


def _experience():
    try:
        from fw.util import experience_store as es
        path = es.current_path()
        with open(path, encoding="utf-8") as f:
            return C.relpath(path), f.read()
    except Exception:  # noqa: BLE001
        return None, ""


def _history(code, trade_date, days=5):
    try:
        from fw.store import db, records
        since = (dt.date.fromisoformat(trade_date) - dt.timedelta(days=days * 2)).isoformat()
        with db.session() as conn:
            adv = records.advice_history(conn, code, since)
            ops = db.rows(conn, "SELECT trade_date, side, qty, price FROM operations WHERE code=? AND trade_date>=? ORDER BY trade_date",
                          (code, since))
        return adv, ops[-6:]
    except Exception:  # noqa: BLE001
        return [], []


def _plan_lines(code, plan, ev) -> list[str]:
    if not plan:
        return []
    from fw import plans as PL
    lines, keys = PL.render(code, plan)
    ev.update(keys)
    return lines


def build(trade_date, task="premarket", slot=None, late=False, research=None, job_run_id=None, monitor=None) -> dict:
    """monitor：盘中分析带走的盯盘事件（fw.monitor.Monitor.take_for_run 的载荷），写进大盘段与逐股段。"""
    from fw import monitor as MON
    from fw import plans as PL
    from fw.signals import build as SB
    from fw.signals import render as SR
    pack = DailyPack(trade_date, job_run_id)
    intraday = task == "intraday"
    tag = (slot or "").replace(":", "")
    sctx = SB.make_ctx(trade_date, task, slot, pack)
    cards = SB.build_cards(trade_date, task, slot, job_run_id, ctx=sctx)
    snap, limits = sctx.snap, sctx.limits
    levels = pack.read("compute/levels.json") or {}
    risk = pack.read("compute/risk_state.json") or {}
    evals = pack.read("compute/eval_summary.json") or {}
    plans = (PL.snapshot(trade_date) or {}).get("plans") or {}
    gate = pack.manifest().get("gate") or {}
    degraded = list(gate.get("degraded") or [])
    if research is not None and not research.get("ok", True):
        degraded.append("research(检索缺失)")
    ev = set()
    mk = snap.get("market") or {}
    title = f"{task}{' ' + slot if slot else ''}，交易日 {pack.trade_date}"

    # ---------------- 大盘（共享前缀）
    M = [f"# 决策上下文（{title}）", "",
         f"- 数据时点：{snap.get('generated_at') or '-'}；最近行情日 {mk.get('a_last_quote_date') or '-'}；A股今日开市 {mk.get('a_open_today')}",
         ]
    if late:
        M.append("- ⚠ 本次运行晚于计划时间（延迟），已用最新数据重算")
    M += ["- 降级/缺失数据：" + ("、".join(degraded) if degraded else "无"), ""]
    mon_md, mon_by_code, mon_keys = MON.context_lines(monitor if intraday else None)
    if mon_md:
        M += mon_md + [""]
        ev |= mon_keys
    M.append("## 大盘信号")
    idx = "、".join(f"{i.get('name')} {_n(i.get('price'))}({_p(i.get('pct'))})" for i in snap.get("indices") or [])
    M.append(f"- 指数：{idx or '-'}")
    M += SR.cards_md(cards["market"])
    ev |= SR.evidence_keys(cards["market"])
    market_md = "\n".join(M) + "\n"

    # ---------------- 账户与两仓
    acc = snap.get("account") or {}
    pr = risk.get("portfolio_risk") or {}
    sv = pack.read("compute/sleeves.json") or {}
    ev.add("account")
    A = ["## 账户与两仓（事实，不压缩）",
         f"- [account] 总资产 {_n(acc.get('total_assets'), 0)}（券商确认于 {acc.get('updated') or '-'}）| 现金 {_n(acc.get('cash_available'), 0)}"
         f" | 市值 {_n(acc.get('market_value'), 0)} | 仓位 {acc.get('position_ratio') or '-'}"]
    for k, label in (("core", "长线仓（6–12 个月兑现）"), ("trade", "短线仓（3 个月内兑现）")):
        s = sv.get(k) or {"budget_frac": None, "budget_yuan": None, "value_yuan": None, "room_yuan": None}
        ev.add(f"sleeve.{k}")
        A.append(f"- [sleeve.{k}] {label}：预算 {_n(s['budget_yuan'], 0)}（总资产 × {s['budget_frac']}）| 市值 {_n(s['value_yuan'], 0)}"
                 f" | 余额 {_n(s['room_yuan'], 0)}" + ("，**已超额度**" if (s["room_yuan"] or 0) < 0 else ""))
    A.append(f"- 现金可用空间（扣现金底线）{_n(levels.get('cash_room_yuan'), 0)}")
    if pr:
        ev.add("risk.portfolio")
        lf, bl = pr.get("known_loss_frac"), (pr.get("limits") or {}).get("portfolio_loss_frac")
        A.append(f"- [risk.portfolio] 组合风险预算（**只提示、不裁剪**）：已知情景损失 {_n((lf or 0) * 100, 1)}% / 预算 {_n((bl or 0) * 100, 0)}%"
                 + ("，**已超预算**" if lf is not None and bl and lf > bl else "")
                 + (f"；提示：{'；'.join(pr.get('alerts') or [])}" if pr.get("alerts") else ""))
    account_md = "\n".join(A) + "\n"

    # ---------------- 逐股
    pos = {str(p.get("code")): p for p in snap.get("positions") or []}
    wl = {str(w.get("code")): w for w in snap.get("watchlist") or []}
    stocks, order = {}, []
    today_adv = {}
    for code in cards["securities"]:
        meta = cards["meta"][code]
        lim = limits.get(code) or {}
        sleeve = (plans.get(code) or {}).get("sleeve") or lim.get("sleeve") or "-"
        S = [f"### {meta.get('name') or code} {code}｜{ROLE[meta['role']]}｜{'长线仓 core' if sleeve == 'core' else '短线仓 trade' if sleeve == 'trade' else '-'}"]
        p = pos.get(code)
        if p:
            S.append(f"- 现价 {_n(p.get('price'), 3)}（{_p(p.get('pct'))}）| 持仓 {_n(p.get('shares'), 0)} 可卖 {_n(p.get('available'), 0)}"
                     + (f" | 成本 {_n(p.get('cost'), 3)} 浮盈亏 {_p(p.get('pnl_pct'), 1)}" if p.get("cost") else "")
                     + (f" | 溢价 {_n(p.get('premium_pct'))}%" if p.get("premium_pct") is not None else ""))
            if p.get("stance"):
                S.append(f"- 当前定位：{_clip(p.get('stance'), 160)}")
        else:
            w = wl.get(code) or {}
            S.append(f"- 现价 {_n(w.get('price') or lim.get('price'), 3)}（{_p(w.get('pct'))}）| 未持仓"
                     + (f" | 入选理由：{_clip(w.get('focus'), 120)}" if w.get("focus") else ""))
        S.append(f"- 上限：可买 ≤ {_n(lim.get('max_buy_qty'), 0)}（{lim.get('max_buy_reason') or '-'}）｜ 可卖 ≤ {_n(lim.get('max_sell_qty'), 0)}"
                 f" ｜ 每手 {lim.get('lot') or 100}" + (f" ｜ 涨停 {_n(lim.get('limit_up'), 3)} 跌停 {_n(lim.get('limit_down'), 3)}" if lim.get("limit_up") else "")
                 if lim else "- 上限：无（不在上限表里，不能给交易动作）")
        adv = (lim.get("advisory") or {}).get("portfolio_risk") or {}
        if adv.get("over_budget") and (lim.get("max_buy_qty") or 0) > 0:
            S.append("  - 提示（不裁剪）：组合风险超预算；如仍买入须在 reason 说明理由")
        S += _plan_lines(code, plans.get(code), ev)
        adv_h, ops = _history(code, pack.trade_date)
        td = [a for a in adv_h if a["trade_date"] == pack.trade_date]
        if intraday and td:
            today_adv[code] = td
            S.append("- 今日已有结论（开盘结论 / 更早时点）：" + "；".join(
                f"{a.get('task')}{(' ' + a['slot']) if a.get('slot') else ''} {a['action']} {_n(a.get('qty'), 0)}"
                f"{' 区间 ' + _n(a.get('zone_lo'), 3) + '~' + _n(a.get('zone_hi'), 3) if a.get('zone_lo') else ''}（{a['validation']}）"
                f"：{_clip(a.get('reason'), 60)}" for a in td[-3:]))
        older = [a for a in adv_h if a["trade_date"] != pack.trade_date][-4:]
        if older or ops:
            S.append("- 近期建议/成交：" + "；".join(f"{a['trade_date'][5:]} {a['action']} {_n(a.get('qty'), 0)}（{a['validation']}）" for a in older)
                     + ("｜成交 " + "；".join(f"{o['trade_date'][5:]} {'买' if o['side'] == 'buy' else '卖'} {_n(o['qty'], 0)}@{_n(o['price'], 3)}" for o in ops) if ops else ""))
        S.append("- 信号：")
        S += SR.cards_md(cards["securities"][code])
        ev |= SR.evidence_keys(cards["securities"][code])
        if mon_by_code.get(code):
            S.append("- 盯盘（自上次分析以来）：")
            S += mon_by_code[code]
        stocks[code] = {"md": "\n".join(S) + "\n", "name": meta.get("name"), "role": meta["role"], "held": meta["held"],
                        "sleeve": sleeve if sleeve in ("core", "trade") else None,
                        "evidence": sorted(SR.evidence_keys(cards["securities"][code])
                                           | {k for k in mon_keys if k.startswith(f"mon.{code}.")})}
        order.append(code)

    # ---------------- 附加（盘前）
    X = []
    if research and research.get("items"):
        X.append("## 联网检索（research_digest，结论只能引用合格来源）")
        for it in research["items"]:
            if it.get("status") != "ok":
                X.append(f"- {it['id']} {_clip(it.get('question'), 60)}：检索缺失（{it.get('error') or it.get('status')}）")
                continue
            ev.add(f"research.{it['id']}")
            X.append(f"- [research.{it['id']}] {it.get('question')}")
            X.append(f"  - 结论：{_clip(it.get('conclusion'), 300)}")
            for s in it.get("sources_ok") or []:
                X.append(f"  - 来源：{_clip(s.get('title'), 50)}（{s.get('published') or '日期未知'}）{s.get('url')}")
    if not intraday:
        X.append("## 复盘与经验")
        if evals.get("date"):
            ev.add("eval")
            X.append(f"- [eval] 上一评估日 {evals['date']}：{_clip(C.dumps(evals.get('summary'), None), 600)}")
        p_, text = _experience()
        if text:
            ev.add("experience")
            X.append(f"- [experience] 经验文档（{p_}）：")
            X.append(_clip(text, 2500))
    extras_md = "\n".join(X) + ("\n" if X else "")

    # ---------------- 硬约束
    K = ["## 硬约束（超出会被校验器裁掉或拒绝）",
         "- 买入数量 ≤ 该标的「可买」上限；卖出 ≤ 「可卖」（T+1 已推导，当天买入的不能当天卖）；数量为整手（688 每手 200）",
         "- 价格区间不得超出涨跌停，离现价不超过 15%；t_pair 必须同时给 zone 与方向正确的 back_zone，数量相同",
         "- 两仓资金 1:1：长线仓、短线仓各自额度见 [sleeve.core] / [sleeve.trade]；某仓余额不足时该仓买入会被裁到可买上限",
         "- 执行计划的批次不是指令：本步执行哪一批由你根据信号判断；执行某一批时 tranche 写批次 id，reason 必须引用对应的 plan.<code>.<批次> 键",
         "- 当天已发过建议的标的，若方向相反须写 override_reason",
         "- 组合风险预算只是提示：超预算的买入不裁剪，但须在 reason 说明为什么仍要买",
         "- evidence 只能引用本文方括号里的键（如 sig.002558.trend_6m、core.002558.below_ma20、plan.600410.e2、trigger.<id>）"]
    constraints_md = "\n".join(K) + "\n"

    md = market_md + "\n" + account_md + "\n## 逐股\n\n" + "\n".join(stocks[c]["md"] for c in order) + "\n" + extras_md + "\n" + constraints_md
    doc = {"task": task, "trade_date": pack.trade_date, "slot": slot,
           "run": {"degraded": degraded, "late": bool(late), "as_of": snap.get("generated_at"),
                   "monitor": {"trigger": (monitor or {}).get("trigger"), "events": len((monitor or {}).get("events") or [])} if monitor else None},
           "blocks": {"market_md": market_md, "account_md": account_md, "extras_md": extras_md, "constraints_md": constraints_md,
                      "stocks": stocks, "order": order, "sleeves": sv, "cards_stats": cards["stats"],
                      "research": [it["id"] for it in (research or {}).get("items") or [] if it.get("status") == "ok"]},
           "limits": limits, "evidence_index": sorted(ev)}
    suffix = task if not intraday else f"intraday_{tag}"
    pack.write_json(f"compute/context_{suffix}.json", "decision_context", C.jsonable(doc), name=f"context_{suffix}", critical=False)
    path = pack.write_md(f"compute/context_{suffix}.md", md, front={"task": task, "slot": slot, "sha256": C.sha256_text(md)},
                         name=f"context_{suffix}_md")
    return {"json": f"compute/context_{suffix}.json", "md": C.relpath(path), "sha256": C.sha256_text(md), "chars": len(md),
            "degraded": degraded, "evidence_keys": len(ev), "stocks": len(order), "cards": cards["stats"]}


def load(trade_date, task="premarket", slot=None) -> tuple[dict, str]:
    pack = DailyPack(trade_date)
    suffix = task if task != "intraday" else f"intraday_{(slot or '').replace(':', '')}"
    return pack.read(f"compute/context_{suffix}.json") or {}, pack.read_md(f"compute/context_{suffix}.md")
