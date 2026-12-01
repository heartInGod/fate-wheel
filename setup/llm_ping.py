"""LLM 连通性测试：.venv/bin/python setup/llm_ping.py [ref ...]（默认测 failover.chain 里的每个模型各发一次最小请求，不打印 Key）。"""
import sys
import os; sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
from fw.llm import config as LC
from fw.llm.client import make_client, LLMError
refs = sys.argv[1:] or LC.failover_cfg().get("chain") or ["default", "fallback"]
print("failover chain:", LC.failover_cfg().get("chain"))
for ref in refs:
    ok, msg = LC.ready(ref)
    print(ref, "ready:", ok, msg)
    if not ok:
        continue
    m = LC.model_cfg(ref)
    m["max_retries"] = 0
    try:
        c = make_client(m).complete("只输出 JSON。", [{"role": "user", "content": '回复 {"pong": true}'}], max_tokens=50)
        print(f"  ok text={c.text.strip()[:80]!r} model={c.model} in={c.input_tokens} out={c.output_tokens} {c.latency_ms}ms stop={c.stop_reason}")
    except LLMError as e:
        print(f"  FAIL[{e.kind}]", str(e)[:300])
