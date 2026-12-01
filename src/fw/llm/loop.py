"""决策循环（第 5.2.4 节）：模型每步只输出一个 fw/turn JSON。

- request：执行只读函数，结果作为观察返回；analyze：按 lens 调分析器（LLM），分析卡作为观察返回；
- 终止分支（由调用方指定：decision 全局决策 / verdict 逐股结论 / selection 选股结论 / final 选股定稿）：交校验器，
  通过/裁剪即结束，拒绝则把原因作为观察返回（最多修改 max_revisions 次）。不传 tools 参数。

上限：步数（每次模型调用一步，默认 20）、时长、累计 token、单次输入 token；连续 3 次格式不合格判失败。
transcript 逐步写 <log_dir>/<日>/llm/<run_id>.json，可离线重放。
"""
from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass, field

from fw import common as C
from fw import schema as SC
from fw.llm.client import BaseClient, LLMError


class LoopError(RuntimeError):
    kind = "loop_error"


class InvalidOutput(LoopError):
    kind = "invalid_output"


class StepLimitExceeded(LoopError):
    kind = "step_limit"


class BudgetExceeded(LoopError):
    kind = "budget"


@dataclass
class Limits:
    max_steps: int = 20
    max_seconds: int = 900
    per_call_input_tokens: int = 120000
    per_decision_tokens: int = 1200000
    max_invalid_streak: int = 3
    max_revisions: int = 3


@dataclass
class LoopResult:
    decision: dict | None
    validation: object | None
    steps: int
    requests: int
    invalid_outputs: int
    revisions: int
    usage: dict
    transcript_path: str | None
    status: str                    # ok / partial / no_decision
    error: str | None = None
    history: list = field(default_factory=list)


def extract_json(text: str):
    """容错解析：去掉 ```json 围栏与前后说明文字，取第一个完整的顶层 JSON 对象。"""
    s = (text or "").strip()
    m = re.search(r"```(?:json)?\s*(\{.*\})\s*```", s, re.S)
    if m:
        s = m.group(1)
    start = s.find("{")
    if start < 0:
        raise ValueError("输出里没有 JSON 对象")
    depth, in_str, esc = 0, False, False
    for i in range(start, len(s)):
        ch = s[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return json.loads(s[start:i + 1])
    raise ValueError("JSON 对象不完整（可能被截断）")


def _obs(step, remaining, **kw):
    o = {"type": "observation", "step": step, "remaining_steps": remaining, **kw}
    if remaining <= 3:
        o["notice"] = f"只剩 {remaining} 步，请准备提交 decision"
    return json.dumps(o, ensure_ascii=False, default=str)


class Transcript:
    def __init__(self, path, meta):
        self.path, self.data = path, {"meta": meta, "steps": []}
        self.flush()

    def add(self, **kw):
        self.data["steps"].append({"at": C.iso(), **kw})
        self.flush()

    def finish(self, **kw):
        self.data["result"] = kw
        self.flush()

    def flush(self):
        if self.path:
            C.write_json_atomic(self.path, self.data)


def run_decision_loop(*, client: BaseClient, system: str, context_md: str, runner, validate, limits: Limits,
                      transcript_path: str | None = None, meta: dict | None = None, budget_check=None,
                      terminal: tuple = ("decision",), on_analyze=None) -> LoopResult:
    """validate(payload) -> ValidationResult（有 accepted / feedback 属性）。

    terminal：本阶段接受的终止分支（decision / verdict / selection / final）；payload 为 decision / final 的内容，
    verdict / selection 为整个 turn。on_analyze(analyses) -> list[dict]：analyze 分支的执行器（None 表示本阶段不支持）。"""
    tr = Transcript(transcript_path, {**(meta or {}), "limits": limits.__dict__, "functions": runner.names()})
    msgs = [{"role": "user", "content": context_md}]
    usage = {"input_tokens": 0, "output_tokens": 0, "cache_read_tokens": 0, "latency_ms": 0, "calls": 0}
    invalid_streak = invalid_total = revisions = n_req = 0
    t_start = time.time()
    last_valid = None
    err = None
    step = 0
    try:
        for step in range(1, limits.max_steps + 1):
            if time.time() - t_start > limits.max_seconds:
                raise BudgetExceeded(f"超过时长上限 {limits.max_seconds}s")
            if usage["input_tokens"] + usage["output_tokens"] > limits.per_decision_tokens:
                raise BudgetExceeded(f"累计 token 超过 {limits.per_decision_tokens}")
            if budget_check:
                budget_check(usage)
            est = (len(system) + sum(len(m["content"]) for m in msgs)) // 2
            if est > limits.per_call_input_tokens:
                raise BudgetExceeded(f"单次输入约 {est} token，超过上限 {limits.per_call_input_tokens}")
            remaining = limits.max_steps - step
            try:
                comp = client.complete(system, msgs)
            except LLMError as e:
                raise LoopError(f"模型调用失败：{e}") from e
            usage["input_tokens"] += comp.input_tokens
            usage["output_tokens"] += comp.output_tokens
            usage["cache_read_tokens"] += comp.cache_read_tokens
            usage["latency_ms"] += comp.latency_ms
            usage["calls"] += 1
            msgs.append({"role": "assistant", "content": comp.text})
            rec = {"step": step, "raw": comp.text, "usage": {"in": comp.input_tokens, "out": comp.output_tokens,
                                                             "cache_read": comp.cache_read_tokens, "ms": comp.latency_ms},
                   "stop_reason": comp.stop_reason}
            # ---- 解析 + schema
            try:
                turn = extract_json(comp.text)
                SC.validate(turn, "fw/turn")
            except (ValueError, SC.SchemaError) as e:
                invalid_streak += 1
                invalid_total += 1
                rec["parse_error"] = str(e)[:500]
                tr.add(**rec)
                if invalid_streak >= limits.max_invalid_streak:
                    raise InvalidOutput(f"连续 {invalid_streak} 次输出不符合 fw/turn：{e}")
                msgs.append({"role": "user", "content": _obs(step, remaining, error=f"输出不符合 fw/turn schema：{str(e)[:600]}",
                                                             hint="只输出一个 JSON 对象，不要代码块或说明文字；字段名用英文")})
                continue
            invalid_streak = 0
            if turn["type"] not in ("request", "analyze") + tuple(terminal) or (turn["type"] == "analyze" and not on_analyze):
                invalid_total += 1
                rec["parse_error"] = f"本阶段不接受 {turn['type']}"
                tr.add(**rec)
                allowed = ["request"] + (["analyze"] if on_analyze else []) + list(terminal)
                msgs.append({"role": "user", "content": _obs(step, remaining, error=f"本阶段只接受 type={'/'.join(allowed)}")})
                continue
            if turn["type"] == "analyze":
                results = on_analyze(turn["analyses"])
                rec.update(type="analyze", why=turn.get("why"), results=[{k: v for k, v in r.items() if k != "analysis"} for r in results])
                tr.add(**rec)
                msgs.append({"role": "user", "content": _obs(step, remaining, analyses=results)})
                continue
            if turn["type"] == "request":
                results = [runner.execute(r) for r in turn["requests"]]
                n_req += len(turn["requests"])
                rec.update(type="request", why=turn.get("why"),
                           results=[{k: (v if k != "data" else f"{len(str(v))} chars") for k, v in r.items()} for r in results])
                tr.add(**rec)
                msgs.append({"role": "user", "content": _obs(step, remaining, results=results)})
                continue
            decision = turn.get("decision") or turn.get("final") or turn
            vr = validate(decision)
            last_valid = (decision, vr)
            rec.update(type=turn["type"], validation={"accepted": vr.accepted, "counts": vr.counts, "feedback": vr.feedback})
            tr.add(**rec)
            if vr.accepted or revisions >= limits.max_revisions:
                status = "ok" if vr.accepted else "partial"
                tr.finish(status=status, steps=step, usage=usage)
                return LoopResult(decision, vr, step, n_req, invalid_total, revisions, usage, transcript_path, status,
                                  history=tr.data["steps"])
            revisions += 1
            msgs.append({"role": "user", "content": _obs(step, remaining, rejected=vr.feedback,
                                                         hint=f"被拒绝的条目请修改或删除后重新提交完整 {turn['type']}；通过的条目保持不变")})
        raise StepLimitExceeded(f"超过 {limits.max_steps} 步仍未提交合格决策")
    except LoopError as e:
        err = f"{e.kind}: {e}"
    tr.finish(status="no_decision" if not last_valid else "partial", steps=step, usage=usage, error=err)
    if last_valid:  # 有过一次被拒绝的决策：丢弃被拒绝条目后作为 partial 返回
        d, vr = last_valid
        return LoopResult(d, vr, step, n_req, invalid_total, revisions, usage, transcript_path, "partial", error=err,
                          history=tr.data["steps"])
    return LoopResult(None, None, step, n_req, invalid_total, revisions, usage, transcript_path, "no_decision", error=err,
                      history=tr.data["steps"])
