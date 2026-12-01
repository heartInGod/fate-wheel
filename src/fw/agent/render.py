"""Decision → 通知文本 / 业务日志 Markdown / 系统告警文本。只渲染通过与裁剪后的建议。"""
from __future__ import annotations

from fw import common as C

ICON = {"buy": "🟢买入", "sell": "🔴卖出", "t_pair": "🔄做T", "hold": "⏸持有", "no_add": "⛔不加仓", "watch": "👀观察"}
TITLE = {"premarket": "持仓早报", "intraday": "盘中提醒", "review": "收盘复盘", "weekly": "周报"}
ACTIONABLE = ("buy", "sell", "t_pair")


def _n(v, nd=3):
    v = C.to_float(v)
    if v is None:
        return "-"
    return f"{v:.{nd}f}".rstrip("0").rstrip(".")


def _zone(z):
    return f"{_n(min(z))}~{_n(max(z))}" if z else "-"


def _cut(s, n):
    s = str(s or "")
    return s if n is None or len(s) <= n else s[:n] + "…"


def action_line(a, fee_hint=True, reason_max=None) -> str:
    s = f"{ICON.get(a['action'], a['action'])} {a.get('name') or ''} {a['code']}"
    if a["action"] == "t_pair":
        zl, bl = a.get("zone") or [], a.get("back_zone") or []
        first = "高抛" if zl and bl and min(zl) > max(bl) else "低吸"
        second = "回补" if first == "高抛" else "卖回"
        s += f" {first} {_zone(zl)} → {second} {_zone(bl)} {int(a.get('qty') or 0)} 股"
    elif a["action"] in ("buy", "sell"):
        s += f" {_zone(a.get('zone'))} {int(a.get('qty') or 0)} 股"
        mid = sum(a["zone"]) / 2 if a.get("zone") else None
        if mid:
            s += f"（约 {mid * (a.get('qty') or 0):,.0f} 元）"
    s += f"｜{_cut(a.get('reason'), reason_max)}"
    if a.get("validation") == "clipped" and a.get("validation_note"):
        s += f"（校验：{a['validation_note']}）"
    if "risk_over_budget" in (a.get("flags") or []):
        s += "（⚠组合风险超预算）"
    return s


NOTIFY_CHANGES_MAX = 8


def notify_text(task, trade_date, slot, decision, actions, *, changes=(), late=False, degraded=(), shadow=False, muted=0) -> str:
    """飞书正文只放精简结论：一句话判断 + 信号变化 + 操作建议（完整分析与全部信号见业务日志）。
    actions 应已去掉控制台标为已读的建议；muted = 去掉的条数（只提示数量）。"""
    head = f"【{TITLE.get(task, task)} {trade_date[5:]}{' ' + slot if slot and task == 'intraday' else ''}】"
    if late:
        head += "（延迟）"
    if shadow:
        head = "[影子] " + head
    lines = [head]
    mv = (decision.get("market_view") or {}).get("summary")
    if mv:
        lines.append(_cut(mv, 80))
    if changes:
        lines.append("信号变化：")
        lines += [f"· {c['name']} {c['lens']}：{c['change']}｜{_cut(c['summary'], 50)}" for c in changes[:NOTIFY_CHANGES_MAX]]
        if len(changes) > NOTIFY_CHANGES_MAX:
            lines.append(f"· 另有 {len(changes) - NOTIFY_CHANGES_MAX} 项，见日志")
    acts = [a for a in actions if a["validation"] != "rejected" and a["action"] in ACTIONABLE]
    if acts or task in ("premarket", "intraday"):
        lines.append("操作建议：" if acts else "操作建议：无")
        lines += ["· " + action_line(a, reason_max=60) for a in acts]
    if muted:
        lines.append(f"· 另有 {muted} 条已读建议未重复发送")
    if degraded:
        lines.append("数据降级：" + _cut("、".join(degraded), 80))
    lines.append("仅供参考，不构成投资建议")
    return "\n".join(lines)


def log_section(task, trade_date, slot, decision, result, *, late=False, degraded=(), llm=None, notify_status=None,
                shadow=False, signals_md=(), muted=()) -> str:
    hm = C.now().strftime("%H:%M")
    name = {"premarket": "盘前分析", "intraday": "盘中分析", "review": "收盘复盘", "weekly": "周报"}.get(task, task)
    L = [f"\n## {slot or hm} {name}（新系统{'·影子' if shadow else ''}{'·延迟' if late else ''}）", ""]
    if not decision:
        L.append(f"- 结论：本次无决策（{(result or {}).get('error') or '模型未给出合格决策'}）")
    else:
        mv = decision.get("market_view") or {}
        L.append(f"- 结论：{mv.get('summary') or '-'}")
        if mv.get("regime_ack"):
            L.append(f"- 市场判断：{mv['regime_ack']}")
        acts = (result or {}).get("actions") or []
        for a in acts:
            mark = {"pass": "", "clipped": "【裁剪】", "rejected": "【拒绝】"}[a["validation"]]
            line = f"- {mark}{action_line(a)}"
            if a.get("vs_system") == "override":
                line += f"｜否决系统倾向：{a.get('override_reason') or ''}"
            if a.get("validation") == "rejected":
                line += f"｜原因：{a.get('validation_note')}"
            flags = [f for f in a.get("flags") or [] if f != "risk_over_budget"]
            if flags:
                line += f"｜标记：{','.join(flags)}"
            L.append(line)
        for u in (result or {}).get("thesis_updates") or []:
            L.append(f"- 前提核实：{u['code']} {u['premise_id']} → {u['status']}｜{u['evidence']}")
        for u in (result or {}).get("stance_updates") or []:
            L.append(f"- 定位调整：{u['code']} → {u['stance']}｜{u['reason']}")
        for u in (result or {}).get("dropped_updates") or []:
            L.append(f"- 未执行的更新：{u.get('code')} {u.get('premise_id') or ''}（{u.get('reason')}）")
        if decision.get("log_markdown"):
            L += ["", decision["log_markdown"].strip(), ""]
    if signals_md:
        L += list(signals_md) + [""]
    if degraded:
        L.append(f"- 数据降级：{'、'.join(degraded)}")
    if llm and llm.get("stages"):
        L.append(f"- 分步：{llm['stages']}")
    if llm:
        L.append(f"- 模型：{llm.get('model')}，{llm.get('steps')} 步 / {llm.get('requests')} 次数据请求 / 格式错误 {llm.get('invalid_outputs')} / "
                 f"校验修改 {llm.get('revisions')}；token 入 {llm.get('input_tokens')} 出 {llm.get('output_tokens')}；耗时 {round((llm.get('latency_ms') or 0) / 1000)}s")
    if notify_status:
        L.append(f"- 通知：{notify_status}")
    if muted:
        L.append("- 已读未重发：" + "、".join(f"{a.get('name') or ''}{a.get('code')} {ICON.get(a['action'], a['action'])}"
                                              for a in muted))
    return "\n".join(L) + "\n"


def system_alert(title, detail, trade_date=None, extra=None) -> str:
    lines = [f"【系统】{title}" + (f" {trade_date[5:]}" if trade_date else ""), str(detail)[:400]]
    if extra:
        lines.append(str(extra)[:600])
    return "\n".join(lines)


def data_summary(context_doc: dict) -> str:
    """LLM 失败时随告警附上的纯数据摘要（不含建议）。"""
    lim = context_doc.get("limits") or {}
    held = [v for v in lim.values() if v.get("held")]
    parts = [f"{v.get('name')} {_n(v.get('price'))}" for v in held[:12]]
    return "持仓现价：" + "、".join(parts) if parts else ""
