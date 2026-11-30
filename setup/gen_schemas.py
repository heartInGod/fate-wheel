"""一次性生成 schemas/*.schema.json（生成后的 JSON 文件是源文件，入 git；改 schema 直接改 JSON 或改本脚本重跑）。"""
import json
import os

OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "schemas")
os.makedirs(OUT, exist_ok=True)

NUM = {"type": ["number", "null"]}
STR = {"type": ["string", "null"]}
OBJ = {"type": "object"}
OBJN = {"type": ["object", "null"]}
ARR = {"type": "array"}
ARRN = {"type": ["array", "null"]}
CODE = {"type": "string", "pattern": r"^([0-9]{6}|[0-9]{4,5}(\.HK)?)$"}


def S(sid, desc, schema, version=1):
    schema = {"$schema": "https://json-schema.org/draft/2020-12/schema", "$id": f"https://fw.local/{sid}/v{version}",
              "title": sid, "description": desc, **schema}
    with open(os.path.join(OUT, f"{sid}.schema.json"), "w", encoding="utf-8") as f:
        json.dump(schema, f, ensure_ascii=False, indent=1)
        f.write("\n")


S("envelope", "所有 data/daily 下 JSON 文件的统一信封；内层 data 由 schema 字段指向的 schema 约束", {
    "type": "object", "additionalProperties": False,
    "required": ["schema", "schema_version", "trade_date", "as_of", "generated_at", "job_run_id", "sources", "errors", "data"],
    "properties": {
        "schema": {"type": "string", "pattern": "^fw/[a-z_]+$"},
        "schema_version": {"type": "integer", "minimum": 1},
        "trade_date": {"type": "string", "pattern": r"^\d{4}-\d{2}-\d{2}$"},
        "as_of": {"type": ["string", "null"], "description": "数据描述的时点"},
        "generated_at": {"type": "string", "description": "落盘时间"},
        "job_run_id": {"type": ["string", "null"]},
        "sources": {"type": "array", "items": {"type": "string"}},
        "errors": {"type": "array", "items": {"type": "object", "required": ["item", "error"],
                                              "properties": {"item": {"type": "string"}, "error": {"type": "string"},
                                                             "at": {"type": "string"}}}},
        "data": {}}})

S("manifest", "每日数据包清单：每个数据集的状态、schema、sha256、错误数、是否关键", {
    "type": "object", "required": ["trade_date", "updated_at", "datasets"],
    "properties": {
        "trade_date": {"type": "string"}, "updated_at": {"type": "string"},
        "ready": {"type": ["boolean", "null"]}, "gate": OBJN,
        "datasets": {"type": "object", "additionalProperties": {
            "type": "object", "required": ["name", "path", "status"],
            "properties": {"name": {"type": "string"}, "path": {"type": "string"}, "schema": STR,
                           "schema_version": {"type": ["integer", "null"]}, "as_of": STR, "generated_at": STR,
                           "sha256": STR, "status": {"enum": ["ok", "partial", "failed", "missing", "skipped"]},
                           "error_count": {"type": "integer"}, "critical": {"type": "boolean"},
                           "job_run_id": STR, "note": STR}}}}})

S("indices", "指数（含隔夜美股/港股）与开市状态", {
    "type": "object", "required": ["indices"],
    "properties": {"market_status": OBJN,
                   "indices": {"type": "array", "items": {"type": "object", "required": ["name"],
                                                          "properties": {"name": {"type": "string"}, "price": NUM, "pct": NUM}}}}})

S("news", "快讯（新浪 7x24）与政策/国家队快讯；正文另渲染为 news/flash.md、news/policy.md", {
    "type": "object", "required": ["flash", "policy"],
    "properties": {"since": STR, "flash": ARRN, "policy": ARRN}})

S("commodity", "关联商品/行业价格", {
    "type": "object", "required": ["series"],
    "properties": {"series": {"type": "array", "items": {"type": "object", "required": ["id"],
                                                         "properties": {"id": {"type": "string"}, "name": STR, "value": NUM,
                                                                        "date": STR, "error": STR}}}}})

S("archives", "公告档案与资料档案同步结果", {
    "type": "object", "required": ["announcements", "profiles"],
    "properties": {"archive_dir": STR, "profile_dir": STR,
                   "announcements": {"type": "array", "items": {"type": "object", "required": ["code", "status"],
                                                                "properties": {"code": {"type": "string"}, "status": {"type": "string"},
                                                                               "new": ARRN, "today": ARRN, "error": STR}}},
                   "profiles": ARR}})

S("security_daily", "单标的数据包：行情、持仓、技术位、资金、两融、公告、新闻、前提", {
    "type": "object", "required": ["code", "name", "held", "quote"],
    "properties": {
        "code": {"type": "string"}, "name": STR, "market": STR,
        "kind": {"enum": ["stock", "etf", "qdii_etf", "hk_stock", None]},
        "held": {"type": "boolean"}, "is_watch": {"type": "boolean"},
        "quote": {"type": ["object", "null"], "properties": {"price": NUM, "prev_close": NUM, "pct": NUM,
                                                             "quote_time": STR, "premium_pct": NUM, "iopv": NUM}},
        "holding": {"type": ["object", "null"], "properties": {"shares": NUM, "available": NUM, "cost": NUM,
                                                               "stance": STR, "base_date": STR, "locked_today": NUM}},
        "tech": OBJN,
        "fund_flow_5d": ARRN, "margin_3d": ARRN, "fund_flow_today": OBJN,
        "announcements_new": ARRN, "announcements_3d": ARRN, "announcements_today": ARRN,
        "news": ARRN, "thesis": OBJN, "commodity": ARRN}})

S("watchlist", "自选股行情与技术位（不含持仓）", {
    "type": "object", "required": ["rows"], "properties": {"rows": {"type": "array", "items": {
        "type": "object", "required": ["code"], "properties": {"code": {"type": "string"}, "name": STR, "price": NUM}}}}})

S("account", "账户快照（来自台账，标注确认日期）", {
    "type": "object", "required": ["account"],
    "properties": {"account": {"type": "object", "properties": {"updated": STR, "total_assets": NUM, "market_value": NUM,
                                                               "cash_available": NUM, "float_pnl": NUM,
                                                               "position_ratio": STR}},
                   "age_days": {"type": ["integer", "null"]}}})

S("breadth", "大盘资金面：宽度、涨跌停、成交额及分位、主力资金、两融余额、外盘（market_flow.collect）", {
    "type": "object", "properties": {"breadth": OBJN, "turnover": OBJN, "main_flow": OBJN, "margin": OBJN,
                                     "external": OBJN, "errors": ARRN}})

S("pulse", "宽基 ETF 量比（国家队迹象）+ 沪市宽基 ETF 份额净申购", {
    "type": "object", "properties": {"pulse": OBJN, "shares": OBJN}})

S("sector_flow", "行业板块资金榜（净流入 Top / 净流出 Top）", {
    "type": "object", "required": ["inflow", "outflow"], "properties": {"inflow": ARRN, "outflow": ARRN}})

S("connect_flow", "沪深港通（南向）资金", {"type": "object", "properties": {"connect": {}}})

S("etf_premium", "持仓 ETF 实时溢价", {"type": "object", "required": ["rows"], "properties": {"rows": ARRN}})

S("intraday_snapshot", "盘中时点快照（兼容旧 snapshot 结构，供规则引擎读取）", {
    "type": "object", "required": ["mode", "positions"],
    "properties": {"mode": {"const": "intraday"}, "slot": STR, "positions": ARR, "watchlist": ARRN, "account": OBJN,
                   "market": OBJN, "errors": ARRN}})

# ------------------------------------------------------------------ L2 计算产物

FLAG = {"type": "object", "required": ["id", "detail"], "properties": {"id": {"type": "string"}, "detail": {"type": "string"}}}

S("regime", "市场状态：宽度分档、动态阈值档位、国家队脉搏分级（只给档位与证据，不给动作）", {
    "type": "object", "required": ["market_regime", "pulse"],
    "properties": {"market_regime": OBJN, "pulse": OBJN, "auto": OBJN}})

S("levels", "持仓与自选的价位、阈值、可卖数量、买入空间（事实与上限）", {
    "type": "object", "required": ["levels"],
    "properties": {"levels": {"type": "array", "items": {"type": "object", "required": ["code", "price"],
                                                         "properties": {"code": {"type": "string"}, "price": NUM,
                                                                        "supports": ARR, "resistances": ARR}}},
                   "watch_levels": ARRN, "portfolio": OBJN, "cash_room_yuan": NUM}})

S("core_state", "长线仓状态：分区、目标价、成本约束、证据 flags、硬上限 limits、提示 advisory；没有 action 字段", {
    "type": "object", "required": ["items", "summary"],
    "properties": {
        "enabled": {"type": "boolean"}, "health": OBJN, "summary": OBJN,
        "items": {"type": "array", "items": {
            "type": "object", "required": ["code", "zone", "flags", "limits", "advisory"],
            "not": {"anyOf": [{"required": ["action"]}, {"required": ["qty"]}]},
            "properties": {"code": {"type": "string"}, "name": STR, "sleeve": STR, "held": {"type": "boolean"},
                           "zone": {"type": "string"}, "target": NUM, "upside_pct": NUM, "price": NUM,
                           "cost": NUM, "breakeven": NUM, "pnl_pct": NUM,
                           "weight_pct": NUM, "target_weight_pct": NUM, "gap_to_target_yuan": NUM,
                           "flags": {"type": "array", "items": FLAG},
                           "limits": {"type": "object", "required": ["max_buy_qty", "max_sell_qty"],
                                      "properties": {"max_buy_qty": {"type": "number", "minimum": 0},
                                                     "max_buy_reason": STR,
                                                     "max_sell_qty": {"type": "number", "minimum": 0}}},
                           "advisory": {"type": "object"},
                           "system_lean": {"type": ["object", "null"]}}}}}})

S("risk_state", "组合风险：情景损失、预算占用、可买容量（一期只作提示，不进入硬上限）", {
    "type": "object", "required": ["portfolio_risk"],
    "properties": {"portfolio_risk": OBJN, "advisory_only": {"type": "boolean"}, "core_risk": ARRN}})

S("triggers", "规则触发的观察（带证据与 EV 统计），不带动作结论", {
    "type": "object", "required": ["slot", "triggers"],
    "properties": {"slot": STR, "triggers": {"type": "array", "items": {
        "type": "object", "required": ["id", "code", "rule", "direction"],
        "properties": {"id": {"type": "string"}, "code": {"type": "string"}, "name": STR, "rule": {"type": "string"},
                       "type": STR, "direction": {"enum": ["up", "down", "buy_side", "sell_side", "neutral"]},
                       "price": NUM, "zone": ARRN, "evidence": {"type": "array", "items": {"type": "string"}},
                       "ev": OBJN, "status": STR, "metrics": OBJN}}},
                   "open_trades": ARRN, "suppressed": ARRN}})

S("thesis_state", "定位前提时效：待核实/存疑/失效", {
    "type": "object", "required": ["items"], "properties": {"items": OBJ}})

S("eval_summary", "上一交易日评估摘要与分信号胜率", {"type": "object", "properties": {"date": STR, "summary": {}}})

S("decision_context", "给 LLM 的决策上下文包（结构化）；context_*.md 为同内容的压缩 Markdown", {
    "type": "object", "required": ["task", "trade_date", "run", "blocks", "limits"],
    "properties": {"task": {"type": "string"}, "trade_date": {"type": "string"}, "slot": STR,
                   "run": {"type": "object", "required": ["degraded"],
                           "properties": {"degraded": {"type": "array", "items": {"type": "string"}},
                                          "late": {"type": "boolean"}, "as_of": STR,
                                          "monitor": {"type": ["object", "null"],
                                                      "description": "盘中：本次带走的盯盘事件（trigger=signal 为盯盘插入的分析）"}}},
                   "blocks": {"type": "object"},
                   "limits": {"type": "object", "description": "按代码给出 max_buy_qty / max_sell_qty / advisory / lot / 涨跌停"},
                   "evidence_index": {"type": "array", "items": {"type": "string"}}}})

# ------------------------------------------------------------------ L3 决策

ZONE = {"type": ["array", "null"], "items": {"type": "number"}, "minItems": 2, "maxItems": 2}
TH_UPD = {"type": "object", "additionalProperties": False, "required": ["code", "premise_id", "status", "evidence"],
          "properties": {"code": {"type": "string"}, "premise_id": {"type": "string"},
                         "status": {"enum": ["成立", "存疑", "失效", "待核实"]},
                         "evidence": {"type": "string", "maxLength": 400}, "source": STR}}
ST_UPD = {"type": "object", "additionalProperties": False, "required": ["code", "stance", "reason"],
          "properties": {"code": {"type": "string"}, "stance": {"type": "string", "maxLength": 300},
                         "reason": {"type": "string", "maxLength": 300}}}
S("decision", "模型的决策输出（唯一产出）", {
    "type": "object", "additionalProperties": False,
    "required": ["task", "trade_date", "market_view", "actions"],
    "properties": {
        "task": {"enum": ["premarket", "intraday", "review", "weekly", "thesis"]},
        "trade_date": {"type": "string", "pattern": r"^\d{4}-\d{2}-\d{2}$"},
        "slot": STR,
        "market_view": {"type": "object", "additionalProperties": False, "required": ["summary"],
                        "properties": {"summary": {"type": "string", "maxLength": 600},
                                       "regime_ack": STR,
                                       "sources": {"type": "array", "items": {"type": "string"}}}},
        "actions": {"type": "array", "maxItems": 30, "items": {
            "type": "object", "additionalProperties": False,
            "required": ["code", "action", "qty", "reason", "evidence", "vs_system", "confidence"],
            "properties": {
                "code": {"type": "string"}, "name": STR,
                "action": {"enum": ["buy", "sell", "t_pair", "hold", "no_add", "watch"]},
                "sleeve": {"enum": ["core", "trade", None]},
                "qty": {"type": "number", "minimum": 0},
                "zone": ZONE, "back_zone": ZONE,
                "valid_until": STR,
                "confidence": {"enum": ["low", "medium", "high"]},
                "reason": {"type": "string", "maxLength": 400},
                "evidence": {"type": "array", "items": {"type": "string"}, "maxItems": 12},
                "vs_system": {"enum": ["agree", "override", "na"]},
                "override_reason": STR,
                "tranche": {"type": ["string", "null"], "description": "执行计划里本步对应的批次 id（e1 / x1 / t）"},
                "plan_flags": {"type": "array", "items": {"enum": ["overdue_exit", "plan_pause", "plan_resume"]}}}}},
        "thesis_updates": {"type": "array", "items": TH_UPD},
        "stance_updates": {"type": "array", "items": ST_UPD},
        "notify": {"type": "object", "additionalProperties": False,
                   "properties": {"send": {"type": "boolean"}, "priority": {"enum": ["low", "normal", "high"]}}},
        "experience_refs": {"type": "array", "items": {"type": "string"}},
        "log_markdown": {"type": ["string", "null"], "maxLength": 6000,
                         "description": "写入业务日志的分析正文（可选；不写则由系统按决策渲染）"}}})

# ------------------------------------------------------------------ v0.2 分层信号
LENS = {"type": "string", "pattern": r"^(market|security|select)\.[a-z0-9_]+$"}
S("signal_card", "信号卡：一个 lens 对一个标的（或大盘）的确定性压缩结果；compression 只决定传多少信息，不决定是否分析", {
    "type": "object", "required": ["id", "lens", "code", "as_of", "compression", "strength", "direction", "summary", "source_hash"],
    "properties": {"id": {"type": "string"}, "lens": LENS, "code": STR, "name": STR, "as_of": STR,
                   "compression": {"enum": ["unchanged", "brief", "full"]},
                   "strength": {"type": "number", "minimum": 0, "maximum": 1},
                   "direction": {"enum": ["positive", "negative", "neutral"]},
                   "summary": {"type": "string", "maxLength": 400}, "facts": OBJN,
                   "evidence_keys": {"type": "array", "items": {"type": "string"}},
                   "raw_ref": STR, "source_hash": {"type": "string"}, "reason": STR, "prev_as_of": STR,
                   "prev_direction": {"enum": ["positive", "negative", "neutral", None]},
                   "change": {"type": ["string", "null"], "description": "信号变化：新事件 / 方向翻转；null 表示没有值得通知的变化"}}})

S("signal_cards", "一次运行（盘前 / 盘中时点 / 选股）生成的全部信号卡", {
    "type": "object", "required": ["run_tag", "registry_version", "market", "securities"],
    "properties": {"run_tag": {"type": "string"}, "registry_version": {"type": "integer"},
                   "market": {"type": "array", "items": {"$ref": "https://fw.local/signal_card/v1"}},
                   "securities": {"type": "object", "additionalProperties": {
                       "type": "array", "items": {"$ref": "https://fw.local/signal_card/v1"}}},
                   "stats": OBJN}})

VERDICT = {
    "type": "object", "additionalProperties": False,
    "required": ["code", "action", "qty", "reason", "evidence", "vs_system", "confidence"],
    "properties": {
        "code": {"type": "string"}, "name": STR,
        "action": {"enum": ["buy", "sell", "t_pair", "hold", "no_add", "watch"]},
        "sleeve": {"enum": ["core", "trade", None]},
        "qty": {"type": "number", "minimum": 0},
        "zone": ZONE, "back_zone": ZONE, "valid_until": STR,
        "confidence": {"enum": ["low", "medium", "high"]},
        "reason": {"type": "string", "maxLength": 400},
        "evidence": {"type": "array", "items": {"type": "string"}, "maxItems": 12},
        "vs_system": {"enum": ["agree", "override", "na"]},
        "override_reason": STR,
        "tranche": {"type": ["string", "null"], "description": "执行计划里本步对应的批次 id（e1/x1/t）"},
        "plan_flags": {"type": "array", "items": {"enum": ["overdue_exit", "plan_pause", "plan_resume"]}},
        "analysis": {"type": ["string", "null"], "maxLength": 600}}}
S("stock_verdict", "逐股结论（v0.2 verdict 分支）：与 decision.actions[] 同构，另带执行计划批次与分析摘要", VERDICT)

S("turn", "决策循环每一步的模型输出：request 请求数据 / analyze 单 lens 分析 / verdict 逐股结论 / decision 全局决策 / selection 选股结论 / final 选股定稿", {
    "oneOf": [
        {"type": "object", "additionalProperties": False, "required": ["type", "requests", "why"],
         "properties": {"type": {"const": "request"}, "why": {"type": "string", "maxLength": 300},
                        "requests": {"type": "array", "minItems": 1, "maxItems": 5, "items": {
                            "type": "object", "additionalProperties": False, "required": ["id", "fn", "args"],
                            "properties": {"id": {"type": "string", "pattern": "^r[0-9]{1,3}$"},
                                           "fn": {"type": "string"}, "args": {"type": "object"}}}}}},
        {"type": "object", "additionalProperties": False, "required": ["type", "analyses", "why"],
         "properties": {"type": {"const": "analyze"}, "why": {"type": "string", "maxLength": 300},
                        "analyses": {"type": "array", "minItems": 1, "maxItems": 3, "items": {
                            "type": "object", "additionalProperties": False, "required": ["lens", "code"],
                            "properties": {"lens": LENS, "code": {"type": ["string", "null"]}}}}}},
        {"type": "object", "additionalProperties": False, "required": ["type", "verdicts"],
         "properties": {"type": {"const": "verdict"},
                        "verdicts": {"type": "array", "minItems": 1, "maxItems": 30,
                                     "items": {"$ref": "https://fw.local/stock_verdict/v1"}},
                        "thesis_updates": {"type": "array", "items": TH_UPD},
                        "stance_updates": {"type": "array", "items": ST_UPD}}},
        {"type": "object", "additionalProperties": False, "required": ["type", "decision"],
         "properties": {"type": {"const": "decision"}, "decision": {"$ref": "https://fw.local/decision/v1"}}},
        {"type": "object", "additionalProperties": False, "required": ["type", "verdicts"],
         "properties": {"type": {"const": "selection"},
                        "verdicts": {"type": "array", "minItems": 1, "maxItems": 400,
                                     "items": {"$ref": "https://fw.local/selection_verdict/v1"}}}},
        {"type": "object", "additionalProperties": False, "required": ["type", "final"],
         "properties": {"type": {"const": "final"}, "final": {"$ref": "https://fw.local/selection_final/v1"}}}]})

# ------------------------------------------------------------------ v0.7 周度选股 / 执行计划
S("universe", "全市场 A 股列表（all_a_shares）与基础过滤结果（screen_base）", {
    "type": "object", "required": ["source", "stale", "rows"],
    "properties": {"source": {"type": "string"}, "stale": {"type": "boolean"}, "as_of": STR, "snapshot": STR,
                   "count": {"type": "integer"},
                   "rows": {"type": "array", "items": {"type": "object", "required": ["code", "name"],
                                                       "properties": {"code": CODE, "name": {"type": "string"},
                                                                      "price": NUM, "pct": NUM, "turnover_rate": NUM,
                                                                      "amount": NUM, "float_mv": NUM, "total_mv": NUM,
                                                                      "pe_ttm": NUM, "pb": NUM, "industry": STR}}},
                   "rejected": ARRN, "rules": OBJN, "errors": ARRN}})

S("selection_signal_card", "选股信号卡（每只候选一张，含各 select.* lens 的事实与压缩档位）", {
    "type": "object", "required": ["id", "code", "name", "as_of", "compression", "strength", "lenses"],
    "properties": {"id": {"type": "string"}, "code": CODE, "name": {"type": "string"}, "industry": STR, "as_of": STR,
                   "compression": {"enum": ["unchanged", "brief", "full"]},
                   "strength": {"type": "number", "minimum": 0, "maximum": 1},
                   "weekly_return_pct": NUM, "return_4w_pct": NUM, "position_pct_from_high": NUM,
                   "turnover_ratio_vs_ma20": NUM, "fund_turn": {"type": ["boolean", "null"]}, "sector_rank": NUM,
                   "lenses": {"type": "object", "additionalProperties": {"$ref": "https://fw.local/signal_card/v1"}},
                   "evidences": {"type": "array", "items": {"type": "string"}}, "risk_flags": ARRN}})

PLAN_SEED = {"type": ["object", "null"], "additionalProperties": False,
             "properties": {"target_position_yuan": {"type": ["number", "null"], "minimum": 0},
                            "entry_tranches": {"type": "integer", "minimum": 1, "maximum": 4},
                            "t_pair_enabled": {"type": "boolean"},
                            "exit_tranches": {"type": "integer", "minimum": 1, "maximum": 3}}}
S("selection_verdict", "选股逐只结论：drill=需要下钻资金/公告/资料后再定（只在初筛阶段用）", {
    "type": "object", "additionalProperties": False, "required": ["code", "decision", "reason"],
    "properties": {"code": CODE, "name": STR,
                   "decision": {"enum": ["select", "reject", "watch", "drill"]},
                   "sleeve": {"enum": ["core", "trade", None]},
                   "horizon_months": {"type": ["integer", "null"], "minimum": 1, "maximum": 12},
                   "expected_return_pct": NUM, "entry_zone": ZONE, "plan_seed": PLAN_SEED,
                   "confidence": {"enum": ["low", "medium", "high", None]},
                   "reason": {"type": "string", "maxLength": 300},
                   "evidence": {"type": "array", "items": {"type": "string"}, "maxItems": 12},
                   "risk_flags": {"type": "array", "items": {"type": "string", "maxLength": 120}, "maxItems": 6}}})

PICK = {"type": "object", "additionalProperties": False, "required": ["code", "reason"],
        "properties": {"code": CODE, "reason": {"type": "string", "maxLength": 200}}}
S("selection_final", "选股定稿：两仓各自的入选名单（按优先级排序）", {
    "type": "object", "additionalProperties": False, "required": ["summary", "core", "trade"],
    "properties": {"summary": {"type": "string", "maxLength": 1200},
                   "core": {"type": "array", "items": PICK, "maxItems": 30},
                   "trade": {"type": "array", "items": PICK, "maxItems": 30},
                   "log_markdown": {"type": ["string", "null"], "maxLength": 6000}}})

S("watchlist_history", "一次周度选股的完整留痕：候选、逐只结论、入选/淘汰、两仓额度", {
    "type": "object", "required": ["select_date", "trade_date", "universe", "selected", "verdicts"],
    "properties": {"select_date": {"type": "string"}, "trade_date": {"type": "string"}, "universe": OBJ,
                   "candidates": {"type": "integer"}, "drilled": {"type": "integer"},
                   "verdicts": ARR, "selected": ARR, "removed": ARR, "kept_out": ARRN,
                   "sleeves": OBJN, "summary": STR, "llm": OBJN}})

TRANCHE = {"type": "object", "required": ["id", "status"],
           "properties": {"id": {"type": "string"}, "target_yuan": NUM, "zone": ZONE, "trigger": STR,
                          "at_return_pct": NUM, "sell_pct": NUM, "date": STR, "qty": NUM, "price": NUM,
                          "status": {"enum": ["pending", "filled", "partial", "paused", "skipped"]}}}
PLAN = {"type": "object", "required": ["code", "sleeve", "horizon_months", "status", "entry", "exit", "t_pair", "plan_version"],
        "properties": {"code": CODE, "name": STR, "sleeve": {"enum": ["core", "trade"]},
                       "horizon_months": {"type": "integer", "minimum": 1, "maximum": 12},
                       "start_date": STR, "horizon_end_date": STR, "expected_return_pct": NUM,
                       "target_position_yuan": NUM, "source": STR,
                       "status": {"enum": ["planning", "building", "holding", "exiting", "closed"]},
                       "entry": {"type": "object", "required": ["tranches"],
                                 "properties": {"average_cost": NUM, "filled_yuan": NUM, "filled_pct": NUM,
                                                "tranches": {"type": "array", "items": TRANCHE}}},
                       "t_pair": {"type": "object", "properties": {"enabled": {"type": "boolean"}, "rule": STR,
                                                                   "max_frac": NUM, "last_done": STR}},
                       "exit": {"type": "object", "required": ["tranches"],
                                "properties": {"trigger": STR, "tranches": {"type": "array", "items": TRANCHE}}},
                       "plan_version": {"type": "integer", "minimum": 1}, "last_review": STR,
                       "closed_reason": STR, "notes": ARRN}}
S("execution_plan", "执行计划：台账（data/portfolio/holding_horizon.json）与每日快照（compute/execution_plan.json，带由成交推导的状态与进度）", {
    "type": "object", "required": ["plans"],
    "properties": {"as_of": STR, "updated_at": STR,
                   "plans": {"type": "object", "additionalProperties": PLAN},
                   "sleeves": OBJN}})

S("research", "联网检索结果（mcode exec 输出）", {
    "type": "object", "required": ["question", "conclusion", "evidence", "sources"],
    "properties": {"question": {"type": "string"},
                   "conclusion": {"type": "string", "description": "200 字以内；查不到写「未检索到」"},
                   "evidence": {"type": "array", "items": {"type": "string"}},
                   "sources": {"type": "array", "minItems": 1, "items": {
                       "type": "object", "required": ["title", "url"],
                       "properties": {"title": {"type": "string"}, "url": {"type": "string"},
                                      "published": {"type": "string"}}}}}})

print("schemas:", sorted(os.listdir(OUT)))
