"""OPS-05 and OPS-06 on the running stack: a trace with a fake TCKN and IBAN is masked in Langfuse.

`make up LANGFUSE=1` first, then `make smoke-langfuse`.
"""

import time
import uuid
from pathlib import Path

import httpx

SECRETS = ("10000000146", "TR330006100519786457841326", "SYNTHETIC-CONTENT")
env = dict(
    line.split("=", 1) for line in Path("/local/.state/collector.env").read_text().splitlines()
)
auth = {"Authorization": env["LANGFUSE_AUTH_HEADER"].strip("'")}
trace_id, root = uuid.uuid4().hex, uuid.uuid4().hex[:16]
start = time.time_ns() - 3_000_000_000


def span(name: str, begin: float, end: float, parent: str, **attributes: str) -> dict[str, object]:
    return {
        "traceId": trace_id, "spanId": uuid.uuid4().hex[:16] if parent else root,
        "parentSpanId": parent, "name": name,
        "startTimeUnixNano": str(start + int(begin * 1e9)),
        "endTimeUnixNano": str(start + int(end * 1e9)),
        "attributes": [{"key": key.replace("__", "."), "value": {"stringValue": value}}
                       for key, value in attributes.items()],
    }  # fmt: skip


spans = [
    span("invoke_agent", 0, 2, "", gen_ai__operation__name="invoke_agent",
         gen_ai__agent__name="claim-triage", gen_ai__agent__version="1.1.0",
         platform__subject__hash="tckn/10000000146"),
    span("chat", 0.2, 1.4, root, gen_ai__operation__name="chat",
         gen_ai__request__model="local-model", gen_ai__input__messages="SYNTHETIC-CONTENT"),
    span("tool", 1.5, 1.8, root, gen_ai__operation__name="execute_tool",
         gen_ai__tool__name="kb.search", error__type="TR330006100519786457841326"),
]  # fmt: skip
body = {"resourceSpans": [{"scopeSpans": [{"spans": spans}]}]}
httpx.post("http://otel-collector:4318/v1/traces", json=body).raise_for_status()

deadline = time.monotonic() + 180
while True:
    reply = httpx.get(
        f"http://langfuse-web:3000/api/public/traces/{trace_id}", headers=auth, timeout=30
    )
    if reply.status_code == 200 and len(reply.json()["observations"]) == 3:
        break
    assert time.monotonic() < deadline, f"trace not in Langfuse: {reply.status_code} {reply.text}"
    time.sleep(3)

trace = reply.json()
steps = sorted(trace["observations"], key=lambda o: o["startTime"])
assert [s["type"] for s in steps] == ["AGENT", "GENERATION", "TOOL"], steps
assert [round(s["latency"], 1) for s in steps] == [2.0, 1.2, 0.3], steps
assert trace["metadata"]["agent_version"] == "1.1.0", trace["metadata"]
assert "tckn/[MASKED]" in reply.text
for secret in SECRETS:
    assert secret not in reply.text, secret
print("ok: Langfuse shows the trace in order, with durations, masked and without content")
