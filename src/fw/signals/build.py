"""一次运行的全部信号卡：盘前（premarket）或盘中时点（intraday HH:MM）。

标的范围 = 全部持仓 + 观察池 + 长线候选（不按任何规则筛选，全部进入模型视野）。
输出 data/daily/<日>/signals/cards_<tag>.json（schema fw/signal_cards），并更新压缩状态与 signal_state 审计。
"""
from __future__ import annotations

from fw import common as C
from fw.daily import DailyPack
from fw.signals import compress as CP
from fw.signals import lenses as LZ
from fw.signals import registry as RG


def run_tag(task, slot):
    return "premarket" if task != "intraday" else (slot or "").replace(":", "")


def securities(snap: dict, core: dict, trade_date: str) -> list[dict]:
    """持仓 + 观察池 + 长线候选 → 统一的 security 字典（带 role）。"""
    from fw.collectors import _recent_ann
    out, seen = [], set()
    for p in snap.get("positions") or []:
        code = str(p.get("code"))
        seen.add(code)
        out.append({**p, "code": code, "name": p.get("position_name") or p.get("name"), "held": True, "role": "held"})
    for w in snap.get("watchlist") or []:
        code = str(w.get("code"))
        if code in seen:
            continue
        seen.add(code)
        sec = {**w, "code": code, "held": False, "role": "watch", "kind": w.get("kind") or "stock"}
        if not sec.get("announcements_3d"):
            sec["announcements_3d"] = _recent_ann(code, 3)
        out.append(sec)
    for code, c in core.items():
        if code in seen or c.get("held") or c.get("sleeve") != "candidate":
            continue
        seen.add(code)
        out.append({"code": code, "name": c.get("name"), "price": c.get("price"), "held": False, "role": "candidate",
                    "kind": c.get("kind") or "stock", "announcements_3d": _recent_ann(code, 3)})
    return out


def make_ctx(trade_date, task, slot, pack: DailyPack | None = None) -> LZ.Ctx:
    from fw.collectors import assemble_snapshot, intraday_snapshot
    from fw.compute import limits_map
    pack = pack or DailyPack(trade_date)
    tag = (slot or "").replace(":", "")
    intraday = task == "intraday"
    snap = (intraday_snapshot(trade_date, slot) if intraday else assemble_snapshot(trade_date)) or {}
    if intraday:  # 盘中快照没有政策快讯 / 板块以外的大盘资金面：沿用盘前数据包
        pre = assemble_snapshot(trade_date)
        for k in ("market_flow", "policy_news", "market_pulse", "connect_flow", "indices"):
            snap.setdefault(k, pre.get(k))
        snap["sector_flow_in"] = snap.get("sector_flow_in") or pre.get("sector_flow_in")
        snap["sector_flow_out"] = snap.get("sector_flow_out") or pre.get("sector_flow_out")
        snap["sector_flows"] = snap.get("sector_flows") or pre.get("sector_flows")
        snap.setdefault("generated_at", (snap.get("market") or {}).get("now"))
    reg = (pack.read(f"compute/regime_{tag}.json") if intraday else None) or pack.read("compute/regime.json") or {}
    if intraday and not reg.get("market_regime"):
        reg = {**(pack.read("compute/regime.json") or {}), **{k: v for k, v in reg.items() if v}}
    levels = {str(x.get("code")): x for x in (pack.read("compute/levels.json") or {}).get("levels") or []}
    core = {c["code"]: c for c in (pack.read("compute/core_state.json") or {}).get("items") or []}
    thesis = (pack.read("compute/thesis_state.json") or {}).get("items") or {}
    trig = (pack.read(f"compute/triggers_{tag}.json") if intraday else {}) or {}
    return LZ.Ctx(trade_date=pack.trade_date, task=task, slot=slot, snap=snap, regime=reg, levels=levels, core=core,
                  thesis=thesis, triggers=trig.get("triggers") or [], limits=limits_map(trade_date, slot if intraday else None),
                  index_window=pack.read("market/index_window.json") or {})


def _run(builder, ctx, entry, sec=None):
    try:
        return builder(ctx, entry, sec) if sec is not None else builder(ctx, entry)
    except Exception as e:  # noqa: BLE001  单个 lens 出错不影响其他信号
        return [LZ.missing(entry["id"], (sec or {}).get("code"), (sec or {}).get("name"), ctx.as_of,
                           f"构造失败 {type(e).__name__}: {str(e)[:80]}")]


def build_cards(trade_date, task="premarket", slot=None, job_run_id=None, *, ctx: LZ.Ctx | None = None,
                state_file: str | None = None, write=True) -> dict:
    cadence = "intraday" if task == "intraday" else "premarket"
    pack = DailyPack(trade_date, job_run_id)
    ctx = ctx or make_ctx(trade_date, task, slot, pack)
    regd = RG.by_id()
    tag = run_tag(task, slot)
    market = []
    for e in RG.entries(cadence, "market"):
        market += _run(LZ.BUILDERS.get(e.get("builder") or e["id"]) or LZ.generic_fields, ctx, e)
    secs = securities(ctx.snap, ctx.core, ctx.trade_date)
    by_code, meta = {}, {}
    sec_entries = RG.entries(cadence, "security")
    for s in secs:
        cards = []
        for e in sec_entries:
            cards += _run(LZ.BUILDERS.get(e.get("builder") or e["id"]) or LZ.generic_fields, ctx, e, s)
        by_code[s["code"]] = cards
        meta[s["code"]] = {"name": s.get("name"), "role": s["role"], "held": s["held"]}
    state = CP.load_state(state_file)
    allc = market + [c for v in by_code.values() for c in v]
    audit = CP.compress(allc, regd, state, trade_date=ctx.trade_date, run_tag=tag)
    stats = {"cards": len(allc), "securities": len(by_code),
             **{k: sum(c["compression"] == k for c in allc) for k in ("unchanged", "brief", "full")}}
    doc = {"run_tag": tag, "registry_version": RG.version(), "market": market, "securities": by_code, "stats": stats}
    if write:
        CP.save_state(state, state_file)
        CP.save_audit(ctx.trade_date, tag, audit)
        pack.write_json(f"signals/cards_{tag}.json", "signal_cards", C.jsonable(doc), name=f"signals/cards_{tag}",
                        as_of=ctx.as_of, critical=False)
    doc["meta"] = meta
    return doc
