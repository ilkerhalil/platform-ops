"""OPS-05 and OPS-06 on the running stack: the trace of a real run is complete in Elasticsearch,
in the right order, with TCKN and IBAN masked.

`make up ELASTIC=1 publish` first, then `make smoke-elastic`.
"""

import json
import time
import uuid
from collections import Counter
from typing import Any

import httpx
from cluster import secret_of
from e2e import IBAN, STATEMENT, TCKN, finished, mock_case, model_requests, start, until, user

SEARCH = "http://127.0.0.1:9200/traces-agents.otel-default/_search"
READER = {"Authorization": secret_of("trace", "TRACE_ELASTIC_AUTHORIZATION")}


def documents(trace_id: str) -> tuple[list[dict[str, Any]], str]:
    """The trace as trace-reader's key sees it, oldest first, and the raw answer."""
    query = {
        "query": {"term": {"trace_id": trace_id}},
        "sort": [{"@timestamp": "asc"}, {"span_id": "asc"}],
        "size": 500,
    }
    reply = httpx.post(SEARCH, headers=READER, json=query, timeout=30).raise_for_status()
    return [hit["_source"] for hit in reply.json()["hits"]["hits"]], reply.text


def operation(document: dict[str, Any]) -> str:
    return str(document.get("attributes", {}).get("gen_ai.operation.name", ""))


def real_run() -> None:
    mock_case(STATEMENT | {"currency": f"TRY {TCKN} {IBAN}"})
    marker = uuid.uuid4().hex[:8]
    run_id = start("claim-triage", f"Ekstre borcum? {TCKN} {IBAN} {marker}")
    run = finished(run_id)
    assert run["status"] == "completed", f"{run['status']} {run['error']}"
    model_calls = len(model_requests(marker))

    def complete() -> Any:
        found, raw = documents(run["trace_id"])
        own = [d for d in found if d["resource"]["attributes"]["service.name"] != "policy-service"]
        chats = [d for d in own if operation(d) == "chat"]
        roots = [d for d in own if operation(d) == "invoke_agent"]
        # The services send on their own clocks: the trace is whole when all of them are in.
        services = {d["resource"]["attributes"]["service.name"] for d in found}
        whole = services >= {"agent-box", "agentgateway", "litellm", "policy-service"}
        return (found, raw) if whole and len(roots) == 1 and len(chats) >= model_calls else None

    found, raw = until("the whole trace in Elasticsearch", complete, 90)
    assert TCKN not in raw and IBAN not in raw, "raw TCKN or IBAN in Elasticsearch"
    root = next(d for d in found if operation(d) == "invoke_agent")
    assert root["attributes"]["platform.run.id"] == run_id, root
    box = [d for d in found if d["resource"]["attributes"]["service.name"] == "agent-box"]
    steps = [operation(d) for d in box if operation(d) in ("chat", "execute_tool")]
    # The question, the statement tool, the answer: in that order, all inside the run.
    assert steps == ["chat", "execute_tool", "chat"], steps
    assert box[0] == root, [operation(d) for d in box]
    end = float(root["@timestamp"]) + root["duration"] / 1e6
    assert all(float(d["@timestamp"]) + d["duration"] / 1e6 <= end + 1 for d in box), "outside run"

    reply = httpx.get(f"http://127.0.0.1:8405/v1/runs/{run_id}/digest", headers=user(), timeout=60)
    text = reply.raise_for_status().json()["text"]
    assert TCKN not in text and IBAN not in text and "card.get_statement" in text, text
    print(f"ok: {run_id}, {len(found)} spans, {model_calls} model calls, trace {run['trace_id']}")
    lines = Counter(f"{d['resource']['attributes']['service.name']}: {d['name']}" for d in found)
    for line, count in lines.items():
        print(f"    {count} x {line}")


def masked_attribute() -> None:
    """Nothing of a real run puts a number into an attribute, so one span is made that does."""
    trace_id, now = uuid.uuid4().hex, time.time_ns()
    attributes = {
        "gen_ai.operation.name": "execute_tool",
        "gen_ai.tool.name": "kb.search",
        "platform.subject.hash": f"tckn/{TCKN}",
        "error.type": IBAN,
        "gen_ai.input.messages": "SYNTHETIC-CONTENT",
    }
    span = {
        "traceId": trace_id, "spanId": uuid.uuid4().hex[:16], "name": "tool",
        "startTimeUnixNano": str(now - 10**9), "endTimeUnixNano": str(now),
        "attributes": [{"key": k, "value": {"stringValue": v}} for k, v in attributes.items()],
    }  # fmt: skip
    body = {"resourceSpans": [{"scopeSpans": [{"spans": [span]}]}]}
    httpx.post("http://127.0.0.1:4318/v1/traces", json=body).raise_for_status()
    found, raw = until("the span", lambda: (r := documents(trace_id))[0] and r, 90)
    for secret in (TCKN, IBAN, "SYNTHETIC-CONTENT"):
        assert secret not in raw, secret
    stored = found[0]["attributes"]
    assert stored["platform.subject.hash"] == "tckn/[MASKED]", stored
    assert stored["error.type"] == "[MASKED]", stored
    print(f"ok: stored masked and without content: {json.dumps(stored, ensure_ascii=False)}")


real_run()
masked_attribute()
