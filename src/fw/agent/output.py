"""L4 输出：业务日志（只追加）、通知（去重、落库、影子期不发送）、系统告警。

- 业务日志：live → data/report/yyyyMMdd.md；shadow → data/shadow/report/yyyyMMdd.md。
- 通知：按 dedup_key（如 20261127-premarket）去重，重跑不会重复发；失败不重试，记录原因。
  影子期只记录到 notifications（status=shadow），不真正发送。
- 只发正文、不发文件（沿用 AGENTS.md 约定）。
"""
from __future__ import annotations

import os

from fw import common as C


def report_path(trade_date) -> str:
    d = C.compact_date(trade_date)
    if C.is_shadow():
        return os.path.join(C.abspath(C.system_config()["shadow_dir"]), "report", f"{d}.md")
    return os.path.join(C.ROOT, "data", "report", f"{d}.md")


def append_log(trade_date, text) -> str:
    p = report_path(trade_date)
    if not os.path.exists(p):
        C.append_text(p, f"# {C.norm_date(trade_date)} 持仓分析日志\n")
    return C.append_text(p, text if text.startswith("\n") else "\n" + text)


def _send(text) -> tuple[bool, str, str]:
    import notify as N  # src/agent/notify.py
    cfg = N.load_config()
    ch = cfg.get("channel")
    if ch == "feishu":
        ok, info = N.send_feishu(cfg, text)
    elif ch == "wechat":
        ok, info = N.send_wechat(cfg, text)
    else:
        ok, info = False, f"未知通知渠道 {ch}"
    return ok, info, ch or "?"


def notify(kind, text, dedup_key, decision_id=None, force_shadow=None) -> str:
    """返回状态：sent / shadow / skipped(dup) / failed:<原因>。"""
    from fw.store import db, records
    shadow = C.is_shadow() if force_shadow is None else force_shadow
    with db.session() as conn:
        if records.notification_sent(conn, dedup_key):
            return "skipped(已发送过)"
        if shadow:
            records.save_notification(conn, channel="shadow", kind=kind, dedup_key=dedup_key, body=text, status="shadow",
                                      decision_id_=decision_id)
            return "shadow(影子期只记录不发送)"
    try:
        ok, info, ch = _send(text)
    except Exception as e:  # noqa: BLE001
        ok, info, ch = False, f"{type(e).__name__}: {e}", "?"
    with db.session() as conn:
        records.save_notification(conn, channel=ch, kind=kind, dedup_key=dedup_key, body=text,
                                  status="sent" if ok else "failed", error=None if ok else str(info)[:500],
                                  decision_id_=decision_id)
    return "sent" if ok else f"failed:{str(info)[:120]}"


def alert(title, detail, trade_date=None, extra=None, dedup_key=None) -> str:
    from fw.agent.render import system_alert
    text = system_alert(title, detail, trade_date, extra)
    key = dedup_key or f"system-{C.now().strftime('%Y%m%d%H%M')}-{C.sha256_text(title)[:8]}"
    try:
        import logroll
        logroll.logger("fw.alert").warning("ALERT %s: %s", title, str(detail)[:300], extra={"file_only": True})
    except Exception:  # noqa: BLE001
        pass
    return notify("system", text, key)
