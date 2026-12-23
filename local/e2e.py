"""The whole chain on the local stack with real parts: platform-api, worker, runtime-controller,
boxes, agentgateway, policy-service, LiteLLM, docket, the Collector. Run it with `make e2e`.

Each step is one claim about the system; a failed step does not stop the others.
"""

import base64
import json
import subprocess
import sys
import time
import traceback
import uuid
from collections.abc import Callable
from typing import Any

import httpx
import jwt
from cluster import LOCAL, STATE, kubectl, secret_of
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest

API = "http://127.0.0.1:8401"
GATEWAY = "http://127.0.0.1:8410"
LITELLM = "http://127.0.0.1:4000"
MOCK = "http://127.0.0.1:8420"
STUBS = "http://127.0.0.1:8000"
TENANT = "kartlar"
# A value nothing but the statement tool knows.
DEBT = "73519.42"
STATEMENT = {"period_debt": 73519.42, "minimum_payment": 100, "due_date": "2026-12-28",
             "currency": "TRY", "card_last4": "4821"}  # fmt: skip
TCKN, IBAN = "10000000146", "TR330006100519786457841326"
# The fake model reports 11 prompt and 7 completion tokens; 1 and 2 USD per million.
CALL_COST = (11 * 1.0 + 7 * 2.0) / 1e6
TERMINAL = {"completed", "handed_off", "cancelled", "frozen", "failed", "rejected"}


def until(what: str, check: Callable[[], Any], seconds: float = 120) -> Any:
    deadline = time.monotonic() + seconds
    last: Exception | None = None
    while time.monotonic() < deadline:
        try:
            if result := check():
                return result
        except (httpx.HTTPError, RuntimeError) as exc:
            last = exc
        time.sleep(1)
    raise AssertionError(f"timed out after {seconds:.0f}s waiting for {what} ({last})")


def user(sub: str = "e2e-user", role: str = "developer") -> dict[str, str]:
    claims = {
        "iss": "local-idp", "aud": "platform-api", "sub": sub, "client_id": "ic-portal",
        "tenant": TENANT, "roles": [role], "exp": int(time.time()) + 600,
    }  # fmt: skip
    key = (STATE / "oidc" / "key.pem").read_text()
    token = jwt.encode(claims, key, algorithm="RS256", headers={"kid": "local"})
    return {"Authorization": f"Bearer {token}"}


def invoke(agent: str, text: str, key: str | None = None) -> httpx.Response:
    return httpx.post(
        f"{API}/v1/agents/{TENANT}/{agent}/runs",
        headers=user() | {"Idempotency-Key": key or uuid.uuid4().hex},
        json={"input": {"text": text}},
        timeout=30,
    )


def start(agent: str, text: str) -> str:
    response = invoke(agent, text)
    assert response.status_code == 202, f"invoke: {response.status_code} {response.text}"
    return str(response.json()["run_id"])


def get_run(run_id: str) -> dict[str, Any]:
    response = httpx.get(f"{API}/v1/runs/{run_id}", headers=user(), timeout=10)
    run: dict[str, Any] = response.raise_for_status().json()
    return run


def finished(run_id: str, seconds: float = 150) -> dict[str, Any]:
    def check() -> Any:
        run = get_run(run_id)
        return run if run["status"] in TERMINAL else None

    run: dict[str, Any] = until(f"{run_id} to end", check, seconds)
    return run


def events(run_id: str) -> list[dict[str, Any]]:
    """The event stream of a run that has ended."""
    response = httpx.get(f"{API}/v1/runs/{run_id}/events", headers=user(), timeout=30)
    lines = response.raise_for_status().text.splitlines()
    return [json.loads(line[6:]) for line in lines if line.startswith("data: ")]


def tool_steps(run_id: str) -> list[dict[str, Any]]:
    return [
        e["data"]
        for e in events(run_id)
        if e["type"] == "step_finished" and "tool" in e["data"]
    ]  # fmt: skip


def jobs(run_id: str) -> list[dict[str, Any]]:
    out = kubectl("-n", "agent-runs", "get", "jobs", "-l", f"platform.local/run-id={run_id}",
                  "-o", "json")  # fmt: skip
    items: list[dict[str, Any]] = json.loads(out)["items"]
    return items


def key_status(run_id: str) -> int:
    """Does LiteLLM still know the key runtime-controller made for this run?"""
    master = {"Authorization": f"Bearer {secret_of('litellm', 'LITELLM_MASTER_KEY')}"}
    response = httpx.get(
        f"{LITELLM}/key/list",
        params={"key_alias": run_id, "return_full_object": "true"},
        headers=master,
        timeout=20,
    )
    return len(response.raise_for_status().json()["keys"])


def model_requests(marker: str) -> list[dict[str, Any]]:
    """What the model was sent by the run whose question holds `marker`."""
    every = httpx.get(f"{STUBS}/stub/model-requests", timeout=10).raise_for_status().json()
    return [r for r in every if marker in json.dumps(r["messages"])]


def waiting_box(agent: str, seconds: int) -> tuple[str, str]:
    """A run whose box is up and waiting for the model."""
    marker = uuid.uuid4().hex[:8]
    run_id = start(agent, f"Ekstre borcum? {marker} [wait={seconds}]")
    until(f"the box of {run_id} to call the model", lambda: model_requests(marker))
    return run_id, marker


def mock_case(statement: dict[str, Any] = STATEMENT) -> None:
    """The mock serves the one loaded case, so there is always exactly one."""
    httpx.delete(f"{MOCK}/admin/cases/e2e", timeout=10)
    httpx.put(f"{MOCK}/admin/cases/e2e", json={"statement": statement}).raise_for_status()


def mock_calls() -> dict[str, Any]:
    state: dict[str, Any] = httpx.get(f"{MOCK}/admin/cases/e2e").raise_for_status().json()
    return state


def compose(*args: str) -> str:
    done = subprocess.run(
        ["docker", "compose", "-f", str(LOCAL / "compose.yaml"), *args],
        capture_output=True, text=True, check=True, timeout=300,
    )  # fmt: skip
    return done.stdout


def released_digest(agent: str) -> str:
    path = f"/store/versions/{TENANT}/{agent}/1.1.0"
    return compose("exec", "-T", "package-store", "cat", path).strip()


def completes(agent: str, question: str) -> None:
    mock_case()
    run_id = start(agent, question)
    run = finished(run_id)
    assert run["status"] == "completed", f"{run_id}: {run['status']} {run['error']}"
    assert DEBT in str(run["result"]), f"answer lacks the tool's value: {run['result']}"
    assert run["version"] == "1.1.0", run["version"]
    assert run["package_digest"] == released_digest(agent), run["package_digest"]
    assert abs(run["cost_usd"] - 2 * CALL_COST) < 1e-9, f"cost {run['cost_usd']}"
    seen = events(run_id)
    kinds = [e["type"] for e in seen]
    assert {"status", "step_started", "step_finished", "result"} <= set(kinds), kinds
    steps = tool_steps(run_id)
    assert [(s["tool"], s["status"]) for s in steps] == [("card.get_statement", "ok")], steps
    assert [c["tool"] for c in mock_calls()["calls"]] == ["card.get_statement"]
    print(f"  {run_id} completed: {run['result']!r} version {run['version']} "
          f"cost {run['cost_usd']} events {len(seen)}")  # fmt: skip


def step_md_run() -> None:
    completes("claim-triage", "Kartımın ekstre borcu ne kadar?")


def step_code_run() -> None:
    completes("statement-summary", "Ekstremi özetle.")


def step_idempotency() -> None:
    mock_case()
    key = uuid.uuid4().hex
    text = "Ekstre borcum? [wait=5]"
    first, second = invoke("claim-triage", text, key), invoke("claim-triage", text, key)
    ids = [first.json()["run_id"], second.json()["run_id"]]
    assert ids[0] == ids[1], ids
    until("the Job", lambda: jobs(ids[0]))
    finished(ids[0])
    again = invoke("claim-triage", text, key).json()["run_id"]
    found = jobs(ids[0])
    assert again == ids[0] and len(found) == 1, (again, len(found))
    print(f"  three invokes, one run {again}, {len(found)} Job")


def rpc_call(headers: dict[str, str], tool: str) -> httpx.Response:
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": tool, "arguments": {"amount": 100, "installments": 2}}}  # fmt: skip
    accept = {"Accept": "application/json, text/event-stream"}
    return httpx.post(f"{GATEWAY}/mcp", json=body, headers=headers | accept, timeout=20)


def step_ungranted_tool() -> None:
    """A box only offers its manifest's tools, so the refused call is made with a live run's
    token, as hostile code in the box would."""
    mock_case()
    run_id, _ = waiting_box("claim-triage", 20)
    name = "box-" + run_id.removeprefix("run_")
    encoded = kubectl("-n", "agent-runs", "get", "secret", name, "-o",
                      "jsonpath={.data.RUN_TOKEN}")  # fmt: skip
    token = base64.b64decode(encoded).decode()
    claims = jwt.decode(token, options={"verify_signature": False})
    auth = {"Authorization": f"Bearer {token}"}
    params = {"env": "pilot", "subject_type": claims["subject_type"], "subject": claims["sub"]}
    url = f"{GATEWAY}/registry/v1/agents/{TENANT}/claim-triage/resolve"
    resolved = httpx.get(url, headers=auth, params=params, timeout=20).raise_for_status()
    grant = {"x-agent-grant": resolved.json()["grant"]["token"]}
    refused = rpc_call(auth | grant, "card.create_installment")
    assert refused.status_code == 403 and "tool_not_allowed" in refused.text, (
        f"{refused.status_code} {refused.text}"
    )
    bare = rpc_call(auth, "card.get_statement")
    assert bare.status_code == 403 and "missing_grant" in bare.text, (
        f"{bare.status_code} {bare.text}"
    )
    assert mock_calls()["installments"] == [] and mock_calls()["calls"] == []
    print(f"  without the tool in the grant: {refused.status_code} {refused.text}")
    print(f"  without a grant: {bare.status_code} {bare.text}")
    finished(run_id)


def step_write_tool() -> None:
    mock_case()
    run_id = start("claim-taksit", "Borcumun 3000 TL'sini 3 taksit yap.")
    run = finished(run_id)
    steps = tool_steps(run_id)
    state = mock_calls()
    called = [c["tool"] for c in state["calls"]]
    assert state["installments"] == [] and "card.create_installment" not in called, called
    assert run["status"] == "failed" and run["error"]["code"] == "approval_required", run
    denied = [s for s in steps if s["tool"] == "card.create_installment"]
    assert denied and denied[0]["status"] == "denied", steps
    assert "approval_required" in denied[0].get("summary", ""), denied
    print(f"  {run_id} {run['status']} {run['error']['code']}; event {denied[0]}; "
          f"mock calls {called}")  # fmt: skip


def step_cancel() -> None:
    mock_case()
    run_id, _ = waiting_box("claim-triage", 60)
    assert key_status(run_id) == 1, "the run has no LiteLLM key while its box runs"
    response = httpx.post(f"{API}/v1/runs/{run_id}:cancel", headers=user(), timeout=20)
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "cancelled", response.json()["status"]
    until("the Job to be gone", lambda: not jobs(run_id), 90)
    until("the LiteLLM key to be deleted", lambda: key_status(run_id) == 0, 60)
    print(f"  {run_id} cancelled, Job gone, LiteLLM key deleted")


def step_long_run() -> None:
    mock_case()
    run_id, _ = waiting_box("claim-triage", 40)
    run = finished(run_id)
    assert run["status"] == "completed", f"{run['status']} {run['error']}"
    assert DEBT in str(run["result"]), run["result"]
    steps = tool_steps(run_id)
    assert [s["status"] for s in steps] == ["ok"], steps
    seconds = next(
        e["data"]["duration_ms"] / 1000
        for e in events(run_id)
        if e["type"] == "step_finished" and e["data"].get("name") == "model"
    )
    assert seconds > 35, seconds
    print(f"  {run_id} completed; first model call took {seconds:.1f}s, then tool and model ok")


def step_collector_down() -> None:
    compose("stop", "otel-collector")
    try:
        completes("claim-triage", "Kartımın ekstre borcu ne kadar?")
    finally:
        compose("up", "-d", "--no-deps", "--wait", "otel-collector")


def step_policy_down() -> None:
    mock_case()
    run_id, _ = waiting_box("claim-triage", 15)
    compose("stop", "policy-service")
    try:
        run = finished(run_id)
        steps = tool_steps(run_id)
        calls = mock_calls()["calls"]
    finally:
        compose("up", "-d", "--no-deps", "--wait", "policy-service")
    assert calls == [], f"the tool was reached without policy-service: {calls}"
    assert run["status"] == "failed", run["status"]
    assert [s["status"] for s in steps] == ["unavailable"], steps
    print(f"  {run_id} failed {run['error']['code']}; tool step {steps[0]}; mock calls {calls}")


def spans(trace_id: str) -> tuple[list[tuple[str, str]], bytes]:
    raw = httpx.get(f"{STUBS}/stub/traces", timeout=30).raise_for_status().content
    request = ExportTraceServiceRequest()
    request.ParseFromString(raw)
    found = []
    for resource in request.resource_spans:
        service = next(
            (a.value.string_value for a in resource.resource.attributes if a.key == "service.name"),
            "?",
        )
        for scope in resource.scope_spans:
            found += [(service, s.name) for s in scope.spans if s.trace_id.hex() == trace_id]
    return found, raw


def step_trace_and_masking() -> None:
    mock_case(STATEMENT | {"currency": f"TRY {TCKN} {IBAN}"})
    marker = uuid.uuid4().hex[:8]
    run_id = start("claim-triage", f"Ekstre borcum? {marker}")
    run = finished(run_id)
    assert run["status"] == "completed", f"{run['status']} {run['error']}"
    seen = json.dumps(model_requests(marker))
    assert "period_debt" in seen, "the box never gave the tool result to the model"
    assert TCKN not in seen and IBAN not in seen, "the box saw the raw TCKN or IBAN"
    assert "[TCKN]" in seen and "[IBAN]" in seen, "the tool result was not masked for the box"

    def complete() -> Any:
        found, raw = spans(run["trace_id"])
        services = {service for service, _ in found}
        names = [name for _, name in found]
        wanted = {"agent-box", "policy-service"} <= services and any(
            name.startswith("execute_tool") for name in names
        )
        model = any(s not in ("agent-box", "policy-service") for s in services)
        return (found, raw) if wanted and model else None

    try:
        found, raw = until("box, model, policy and tool spans in one trace", complete, 60)
    except AssertionError as exc:
        raise AssertionError(f"{exc}; got {sorted(set(spans(run['trace_id'])[0]))}") from None
    assert TCKN.encode() not in raw and IBAN.encode() not in raw, "raw TCKN or IBAN in traces"
    print(f"  model saw [TCKN] [IBAN]; trace {run['trace_id']}:")
    for service, name in sorted(set(found)):
        print(f"    {service}: {name}")


def unfreeze(agent: str, requester: dict[str, str]) -> httpx.Response:
    asked = httpx.post(f"{agent}:request-unfreeze", headers=requester, timeout=30)
    params = {"request_id": asked.json().get("request_id", 1)}
    approver = user("e2e-sec-2", "security")
    return httpx.post(f"{agent}:unfreeze", headers=approver, params=params, timeout=30)


def step_freeze() -> None:
    mock_case()
    run_id, _ = waiting_box("claim-triage", 60)
    agent = f"{API}/v1/agents/{TENANT}/claim-triage"
    developer = user("e2e-dev")
    frozen = httpx.post(f"{agent}:freeze", headers=developer, json={"reason": "e2e"}, timeout=30)
    assert frozen.status_code == 200, f"freeze: {frozen.status_code} {frozen.text}"
    try:
        run = finished(run_id, 60)
        assert run["status"] == "frozen", run["status"]
        until("the Job to be gone", lambda: not jobs(run_id), 90)
        refused = invoke("claim-triage", "Ekstre borcum?")
        assert refused.status_code == 423, f"invoke: {refused.status_code} {refused.text}"
        first = user("e2e-sec-1", "security")
        asked = httpx.post(f"{agent}:request-unfreeze", headers=first, timeout=30)
        assert asked.status_code == 200, f"request-unfreeze: {asked.status_code} {asked.text}"
        params = {"request_id": asked.json()["request_id"]}
        own = httpx.post(f"{agent}:unfreeze", headers=first, params=params, timeout=30)
        assert own.status_code == 409, f"own approval: {own.status_code} {own.text}"
    finally:
        # The second person unfreezes, also when an assertion failed, so the agent stays usable.
        other = unfreeze(agent, developer)
    assert other.status_code == 200, f"second person: {other.status_code} {other.text}"
    print(f"  {run_id} frozen, Job gone, next invoke 423, own unfreeze 409 "
          f"{own.json()['error']['code']}, second person 200")  # fmt: skip


STEPS = [
    ("1 claim-triage (md) completes with the tool's value, events, cost, version", step_md_run),
    ("2 statement-summary (code) completes", step_code_run),
    ("3 same Idempotency-Key: one run, one Job", step_idempotency),
    ("4a tool outside the grant and call without a grant are denied", step_ungranted_tool),
    ("4b write tool ends approval_required, visible in events, no write", step_write_tool),
    ("6 cancel closes the box and deletes its LiteLLM key", step_cancel),
    ("7 a run longer than 35 s still works", step_long_run),
    ("9 policy-service down: the tool call is refused, never let through", step_policy_down),
    ("8 one trace over box, model, policy and tool; TCKN and IBAN masked", step_trace_and_masking),
    ("10 the Collector down does not stop a run", step_collector_down),
    ("5 freeze stops a long run; 423; unfreeze needs a second person", step_freeze),
]


def main() -> None:
    chosen = [s for s in STEPS if not sys.argv[1:] or s[0].split()[0] in sys.argv[1:]]
    failed = []
    for name, step in chosen:
        print(f"STEP {name}", flush=True)
        began = time.monotonic()
        try:
            step()
        except Exception as exc:  # the next step still runs
            failed.append(name)
            where = traceback.extract_tb(exc.__traceback__)[-1].lineno
            print(f"FAIL {name}: {type(exc).__name__} (line {where}): {exc}", flush=True)
        else:
            print(f"PASS {name} ({time.monotonic() - began:.0f}s)", flush=True)
    print(f"{len(chosen) - len(failed)}/{len(chosen)} steps passed")
    raise SystemExit(1 if failed else 0)


if __name__ == "__main__":
    main()
