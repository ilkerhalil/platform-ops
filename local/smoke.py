"""One run through the whole local platform, with this script playing the box (OPS-03).

`--no-trace` skips the trace checks: `make smoke` runs it a second time with the Collector down.
"""

import asyncio
import os
import sys
import time
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import jwt
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

API = "http://platform-api:8401"
GATEWAY = "http://agentgateway:8410"
LITELLM = "http://litellm:4000"
STUBS = "http://stubs:8000"
MODEL = "kurum-ici-llm@2026-09"
TENANT, AGENT = "kartlar", "claim-triage"
TCKN = "10000000146"


def until(what: str, check: Callable[[], Any], seconds: float = 60) -> Any:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            if result := check():
                return result
        except httpx.HTTPError:
            pass
        time.sleep(0.5)
    raise SystemExit(f"smoke: timed out waiting for {what}")


def ok(response: httpx.Response) -> httpx.Response:
    if response.is_error:
        raise SystemExit(f"smoke: {response.request.url}: {response.status_code} {response.text}")
    return response


def user_token() -> str:
    claims = {
        "iss": "local-idp", "aud": "platform-api", "sub": "smoke-user", "client_id": "ic-portal",
        "tenant": TENANT, "roles": ["developer"], "exp": int(time.time()) + 600,
    }  # fmt: skip
    key = Path("/state/oidc/key.pem").read_text()
    return jwt.encode(claims, key, algorithm="RS256", headers={"kid": "local"})


async def call_tool(headers: dict[str, str], tool: str) -> str:
    async with (
        httpx.AsyncClient(headers=headers, timeout=20) as http,
        streamable_http_client(f"{GATEWAY}/mcp", http_client=http) as (read, write, _),
        ClientSession(read, write) as session,
    ):
        await session.initialize()
        result = await session.call_tool(tool, {})
        assert not result.isError, result.content
        return str(result.content)


def main(check_trace: bool) -> None:
    user = {"Authorization": f"Bearer {user_token()}"}
    statement = {"period_debt": 12450, "minimum_payment": 100, "due_date": "2026-12-28",
                 "currency": "TRY", "card_last4": "4821"}  # fmt: skip
    case = "http://catalog-mock:8420/admin/cases/smoke"
    loaded = httpx.put(case, json={"statement": statement})
    if loaded.status_code != 409:  # 409: an earlier smoke run left the same case there
        ok(loaded)

    accepted = ok(
        httpx.post(
            f"{API}/v1/agents/{TENANT}/{AGENT}/runs",
            headers=user | {"Idempotency-Key": uuid.uuid4().hex},
            json={"input": {"question": "What is my statement debt?"}, "env": "pilot"},
            timeout=20,
        )
    ).json()
    run_id = accepted["run_id"]
    print(f"run accepted: {run_id}")

    def box_request() -> Any:
        response = httpx.get(f"{STUBS}/stub/boxes/{run_id}")
        return response.json() if response.is_success else None

    box = until("the worker to ask for a box", box_request)
    token, traceparent = box["run_token"], box["traceparent"]
    claims = jwt.decode(token, options={"verify_signature": False})
    auth = {"Authorization": f"Bearer {token}", "traceparent": traceparent}
    platform = f"{GATEWAY}/platform/v1/runs/{run_id}"

    assert ok(httpx.get(f"{platform}/input", headers=auth)).json()["input"]["question"]
    resolved = ok(
        httpx.get(
            f"{GATEWAY}/registry/v1/agents/{TENANT}/{AGENT}/resolve",
            headers=auth,
            params={
                "env": "pilot",
                "subject_type": claims["subject_type"],
                "subject": claims["sub"],
            },  # fmt: skip
        )
    ).json()
    grant = resolved["grant"]["token"]
    print("run input and signed grant read through the gateway")

    output = asyncio.run(call_tool(auth | {"x-agent-grant": grant}, "card.get_statement"))
    assert "4821" in output, output
    print("tool call allowed by policy-service and answered by the mock MCP server")

    master = {"Authorization": f"Bearer {os.environ['LITELLM_MASTER_KEY']}"}
    key = ok(
        httpx.post(
            f"{LITELLM}/key/generate",
            headers=master,
            json={
                "metadata": {"tenant": TENANT, "agent": AGENT},
                "models": [MODEL],
                "max_budget": 0.05,
                "duration": "10m",
            },  # fmt: skip
            timeout=30,
        )
    ).json()["key"]
    answer = ok(
        httpx.post(
            f"{LITELLM}/v1/chat/completions",
            headers={"Authorization": f"Bearer {key}", "traceparent": traceparent},
            json={"model": MODEL, "messages": [{"role": "user", "content": output}]},
            timeout=120,
        )
    ).json()["choices"][0]["message"]["content"]
    assert answer
    print("model answered through LiteLLM with a per-run key")

    step = {"type": "step_finished", "ts": datetime.now(UTC).isoformat(), "data": {"name": "smoke"}}
    ok(httpx.post(f"{platform}/events", headers=auth, json={"events": [step]}))
    result = {"status": "completed", "result": {"answer": answer}, "cost_usd": 0.001}
    ok(httpx.post(f"{platform}/result", headers=auth, json=result))
    run = ok(httpx.get(f"{API}/v1/runs/{run_id}", headers=user)).json()
    assert run["status"] == "completed", run
    print("run completed")

    if check_trace:
        check(traceparent, run_id)


def check(traceparent: str, run_id: str) -> None:
    """Our own span, with a fake TCKN, and policy-service's decision arrive in the same trace."""
    trace_id = traceparent.split("-")[1]
    now = str(time.time_ns())
    span = {
        "traceId": trace_id, "spanId": uuid.uuid4().hex[:16], "name": "invoke_agent smoke",
        "startTimeUnixNano": now, "endTimeUnixNano": now,
        "attributes": [
            {"key": "gen_ai.operation.name", "value": {"stringValue": "invoke_agent"}},
            {"key": "gen_ai.agent.name", "value": {"stringValue": AGENT}},
            {"key": "platform.run.id", "value": {"stringValue": run_id}},
            {"key": "platform.subject.hash", "value": {"stringValue": f"tckn/{TCKN}"}},
        ],
    }  # fmt: skip
    body = {"resourceSpans": [{"scopeSpans": [{"spans": [span]}]}]}
    ok(httpx.post("http://otel-collector:4318/v1/traces", json=body))

    def received() -> bytes | None:
        data = httpx.get(f"{STUBS}/stub/traces").content
        wanted = (bytes.fromhex(trace_id), b"execute_tool card.get_statement", b"tckn/[MASKED]")
        return data if all(part in data for part in wanted) else None

    data = until("the trace to reach the trace store", received)
    assert TCKN.encode() not in data
    print("trace exported: same trace id, policy decision present, TCKN masked")


if __name__ == "__main__":
    main(check_trace="--no-trace" not in sys.argv)
