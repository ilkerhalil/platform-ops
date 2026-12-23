"""The whole chain on the local stack with real parts: platform-api, worker, runtime-controller,
boxes, agentgateway, policy-service, LiteLLM, docket, the Collector. Run it with `make e2e`.

Each step is one claim about the system; a failed step does not stop the others.
"""

import base64
import hashlib
import hmac
import json
import subprocess
import sys
import tempfile
import time
import traceback
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import httpx
import jwt
import yaml
from cluster import LOCAL, STATE, kubectl, secret_of
from released import AGENTS

API = "http://127.0.0.1:8401"
GATEWAY = "http://127.0.0.1:8410"
LITELLM = "http://127.0.0.1:4000"
MOCK = "http://127.0.0.1:8420"
STUBS = "http://127.0.0.1:8000"
DOCKET = "http://127.0.0.1:8100"
CONTENT = "http://127.0.0.1:8404"
CATALOG = LOCAL.parent.parent / "agent-catalog"
TOOLS_BEHIND_DEVTOOLS = ["github.create_draft_pr", "github.get_pr", "jira.add_comment",
                         "jira.get_issue"]  # fmt: skip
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
        params={"key_alias": f"{run_id}.1", "return_full_object": "true"},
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
        capture_output=True, text=True, timeout=600,
    )  # fmt: skip
    if done.returncode:
        raise RuntimeError(f"compose {' '.join(args)}: {done.stderr[-2000:]}")
    return done.stdout


def box_token(run_id: str, attempt: int = 1) -> dict[str, str]:
    """The headers of a live box: its run token and docket's grant, as its own code has them."""
    name = f"box-{run_id.removeprefix('run_')}-{attempt}"
    encoded = kubectl("-n", "agent-runs", "get", "secret", name, "-o",
                      "jsonpath={.data.RUN_TOKEN}")  # fmt: skip
    token = base64.b64decode(encoded).decode()
    claims = jwt.decode(token, options={"verify_signature": False})
    auth = {"Authorization": f"Bearer {token}"}
    params = {"env": "pilot", "subject_type": claims["subject_type"], "subject": claims["sub"]}
    url = f"{GATEWAY}/registry/v1/agents/{TENANT}/{claims['agent']}/resolve"
    resolved = httpx.get(url, headers=auth, params=params, timeout=20).raise_for_status()
    return auth | {"x-agent-grant": resolved.json()["grant"]["token"]}


def version_of(agent: str) -> str:
    spec = yaml.safe_load((CATALOG / "agents" / agent / "agent.yaml").read_text("utf-8"))
    return str(spec["version"])


def released_digest(agent: str) -> str:
    path = f"/store/versions/{TENANT}/{agent}/{version_of(agent)}"
    return compose("exec", "-T", "package-store", "cat", path).strip()


def completes(agent: str, question: str) -> None:
    mock_case()
    run_id = start(agent, question)
    run = finished(run_id)
    assert run["status"] == "completed", f"{run_id}: {run['status']} {run['error']}"
    assert DEBT in str(run["result"]), f"answer lacks the tool's value: {run['result']}"
    assert run["version"] == version_of(agent), run["version"]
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


def rpc_call(
    headers: dict[str, str], tool: str, arguments: dict[str, Any] | None = None
) -> httpx.Response:
    arguments = {"amount": 100, "installments": 2} if arguments is None else arguments
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": tool, "arguments": arguments}}  # fmt: skip
    accept = {"Accept": "application/json, text/event-stream"}
    return httpx.post(f"{GATEWAY}/mcp", json=body, headers=headers | accept, timeout=20)


def step_ungranted_tool() -> None:
    """A box only offers its manifest's tools, so the refused call is made with a live run's
    token, as hostile code in the box would."""
    mock_case()
    run_id, _ = waiting_box("claim-triage", 20)
    headers = box_token(run_id)
    auth = {"Authorization": headers["Authorization"]}
    refused = rpc_call(headers, "card.create_installment")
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


def waiting_approval(agent: str, text: str) -> tuple[str, dict[str, Any]]:
    """A run that stopped for a person, and the approval it asks for."""
    run_id = start(agent, text)

    def paused() -> Any:
        status = get_run(run_id)["status"]
        assert status not in TERMINAL, f"{run_id} ended {status}: {get_run(run_id)['error']}"
        return status == "waiting_approval"

    until(f"{run_id} to ask for approval", paused)
    return run_id, approval_of(run_id)


def approval_of(run_id: str) -> dict[str, Any]:
    response = httpx.get(f"{API}/v1/approvals", headers=user(role="approver"),
                         params={"limit": 200}, timeout=20)  # fmt: skip
    mine = [a for a in response.raise_for_status().json() if a["run_id"] == run_id]
    assert len(mine) == 1, f"approvals of {run_id}: {mine}"
    approval: dict[str, Any] = mine[0]
    return approval


def decide(approval: dict[str, Any], sub: str, decision: str = "approve") -> httpx.Response:
    body = {"decision": decision, "reason": "e2e"}
    url = f"{API}/v1/approvals/{approval['approval_id']}:decide"
    return httpx.post(url, headers=user(sub, "approver"), json=body, timeout=20)


def box_gone(run_id: str) -> bool:
    return not any(job.get("status", {}).get("active") for job in jobs(run_id))


TAKSIT = "Borcumun 3000 TL'sini 3 taksit yap."


def step_approval() -> None:
    mock_case()
    run_id, approval = waiting_approval("claim-taksit", f"{TAKSIT} [hold=30]")
    until("the box to close", lambda: box_gone(run_id), 90)
    assert mock_calls()["installments"] == [], "written before the approval"
    own = decide(approval, "e2e-user")
    assert own.status_code == 403 and "self_approval" in own.text, f"{own.status_code} {own.text}"
    other = decide(approval, "e2e-approver")
    assert other.status_code == 200, f"{other.status_code} {other.text}"
    until("the write", lambda: mock_calls()["installments"], 90)
    headers = until("the new box", lambda: box_token(run_id, 2), 60)
    for arguments in ({"amount": 100, "installments": 2}, {"amount": 3000, "installments": 3}):
        refused = rpc_call(headers, "card.create_installment", arguments)
        assert refused.status_code == 403 and "approval_required" in refused.text, (
            f"{arguments}: {refused.status_code} {refused.text}"
        )
    run = finished(run_id)
    assert run["status"] == "completed", f"{run['status']} {run['error']}"
    written = mock_calls()["installments"]
    assert len(written) == 1 and written[0]["amount"] == 3000, written
    print(f"  {run_id}: asked, box closed, starter refused, approved, box 2, one write; "
          f"other and repeated arguments refused; {run['result']!r}")  # fmt: skip


def step_denied() -> None:
    mock_case()
    run_id, approval = waiting_approval("claim-taksit", TAKSIT)
    assert decide(approval, "e2e-approver", "deny").status_code == 200
    run = finished(run_id)
    assert mock_calls()["installments"] == [], mock_calls()["installments"]
    assert approval_of(run_id)["status"] == "denied"
    print(f"  {run_id} {run['status']} after a denial: {run['result']!r}; no write")


def step_expired() -> None:
    mock_case()
    run_id, approval = waiting_approval("claim-taksit", TAKSIT)
    run = finished(run_id, 200)
    assert approval_of(run_id)["status"] == "expired", approval_of(run_id)
    late = decide(approval, "e2e-approver")
    assert late.status_code == 409, f"{late.status_code} {late.text}"
    assert mock_calls()["installments"] == [], mock_calls()["installments"]
    print(f"  {run_id} {run['status']} {run['error']}; late approval 409; no write")


def runs_of(agent: str) -> list[str]:
    response = httpx.get(f"{API}/v1/runs", headers=user(), params={"agent": agent, "limit": 200},
                         timeout=20)  # fmt: skip
    return [r["run_id"] for r in response.raise_for_status().json()]


def stub(name: str) -> Any:
    return httpx.get(f"{STUBS}/stub/{name}", timeout=10).raise_for_status().json()


def step_webhook_and_taint() -> None:
    key = f"KAN-{int(time.time()) % 10**8}"  # the tool schema allows 9 digits at most
    issue = {"key": key, "fields": {"summary": "yorum ekle", "description": "Dis metin.",
                                    "project": {"key": "KAN"}}}  # fmt: skip
    event = {"webhookEvent": "jira:issue_created", "issue": issue, "user": {"accountId": "u1"}}
    body = json.dumps(event).encode()
    secret = secret_of("platform", "PLATFORM_JIRA_WEBHOOK_SECRET").encode()
    signature = "sha256=" + hmac.new(secret, body, hashlib.sha256).hexdigest()
    before = set(runs_of("ticket-helper"))
    deliveries = [
        httpx.post(f"{API}/v1/webhooks/jira", content=body, timeout=20,
                   headers={"X-Hub-Signature": signature, "Content-Type": "application/json"})
        for _ in range(2)
    ]  # fmt: skip
    assert [d.status_code for d in deliveries] == [202, 202], [d.text for d in deliveries]
    assert [d.json()["duplicate"] for d in deliveries] == [False, True]
    run_id = until("the run of the event", lambda: set(runs_of("ticket-helper")) - before).pop()
    until("its approval", lambda: get_run(run_id)["status"] == "waiting_approval")
    assert key not in stub("jira-comments") or not stub("jira-comments")[key]
    assert decide(approval_of(run_id), "e2e-approver").status_code == 200
    run = finished(run_id)
    assert run["status"] == "completed", f"{run['status']} {run['error']}"
    assert set(runs_of("ticket-helper")) - before == {run_id}, "a second run"
    written = stub("jira-comments")[key]
    assert len(written) == 1, written
    read = [s["status"] for s in tool_steps(run_id) if s["tool"] == "jira.get_issue"]
    assert read == ["ok"], tool_steps(run_id)
    print(f"  two deliveries, one run {run_id}; it read the issue, its comment waited for "
          f"approval, then one comment")  # fmt: skip


def docket_headers() -> dict[str, str]:
    key = (STATE / "prometheus" / "docket-audit.key").read_text()
    return {"Authorization": f"Bearer {key}"}


def catalog_tools() -> dict[str, dict[str, Any]]:
    response = httpx.get(f"{DOCKET}/v1/catalogs/tools", headers=docket_headers(), timeout=20)
    found = response.raise_for_status().json()
    entries = found.get("tools", found) if isinstance(found, dict) else found
    if isinstance(entries, list):
        return {e["name"]: e for e in entries}
    return dict(entries)


def step_devtools() -> None:
    registered = catalog_tools()
    hashes = {name: registered[name]["schema_hash"] for name in TOOLS_BEHIND_DEVTOOLS}
    assert all(hashes.values()), hashes
    before = len(stub("pulls"))
    run_id, approval = waiting_approval("ticket-helper", "Sentetik taslak PR ac.")
    assert len(stub("pulls")) == before and approval["tool"] == "github.create_draft_pr"
    assert decide(approval, "e2e-approver").status_code == 200
    run = finished(run_id)
    assert run["status"] == "completed", f"{run['status']} {run['error']}"
    pulls = stub("pulls")
    # An open PR for the same branches is returned, not opened twice.
    assert len(pulls) == max(before, 1) and pulls[0]["draft"] is True, pulls
    print(f"  4 tools in docket's catalog with schema_hash; {run_id} opened one draft PR")


def approve_schema(name: str, entry: dict[str, Any], schema_hash: str) -> None:
    """The security team's approval of one tool, as docket stores it."""
    key = secret_of("publish", "REGISTRY_API_KEY")
    body = {k: entry[k] for k in ("owner", "kind", "required_scopes")}
    body["schema_hash"] = schema_hash
    httpx.put(f"{DOCKET}/v1/catalogs/tools/{name}", json=body, timeout=20,
              headers={"Authorization": f"Bearer {key}"}).raise_for_status()  # fmt: skip


def step_changed_schema() -> None:
    entry = catalog_tools()["jira.get_issue"]
    run_id = start("ticket-helper", f"Merhaba [wait=60] {uuid.uuid4().hex[:8]}")
    headers = until("the box", lambda: box_token(run_id))

    def call() -> httpx.Response:
        return rpc_call(headers, "jira.get_issue", {"key": "KAN-1"})

    first = call()
    assert first.status_code == 200, f"before: {first.status_code} {first.text}"
    approve_schema("jira.get_issue", entry, "sha256:" + "0" * 64)
    try:
        refused = until(
            "the changed schema to close the tool",
            lambda: (r := call()).status_code == 403 and r, 90,
        )  # fmt: skip
        assert "tool_schema_changed" in refused.text, refused.text
    finally:
        approve_schema("jira.get_issue", entry, entry["schema_hash"])
    until("the approval in docket to open it", lambda: call().status_code == 200, 90)
    print("  closed with 403 tool_schema_changed, open again after the approval")
    finished(run_id)


def opa_data(path: str) -> Any:
    url = "http://127.0.0.1:8181/v1/data/"
    code = f"import sys,urllib.request as u;print(u.urlopen('{url}'+sys.argv[1]).read().decode())"
    return json.loads(compose("exec", "-T", "policy-service", "python", "-c", code, path))


def policy_holds_the_releases() -> bool:
    """OPA pulls the bundle a few seconds after a release; until then the gateway refuses."""
    facts = opa_data("platform_data/facts/pilot").get("result", {})
    approved = opa_data("platform_data/tools").get("result", {})
    for agent in AGENTS:
        folder = next(d for d in (LOCAL, CATALOG) if (d / "agents" / agent).is_dir())
        tenant = yaml.safe_load((folder / "agents" / agent / "agent.yaml").read_text())["tenant"]
        versions = facts.get(tenant, {}).get(agent.replace("-", "_"))
        if not versions:
            return False
        if any(set(v["tools"]) - approved.get(tenant, {}).keys() for v in versions.values()):
            return False
    return True


def step_bundle_follows_docket() -> None:
    out = compose(
        "run", "--rm", "--no-deps", "--env-from-file", str(STATE / "publish.env"),
        "--entrypoint", "/opt/venv/bin/python", "--user", "0", "-w", "/tmp",
        "-v", f"{LOCAL}:/local:ro", "-v", f"{CATALOG}:/catalog:ro",
        "-v", "platform-local_store:/store", "-e", "PYTHONPATH=/local",
        "-e", "EVAL_EXECUTOR=rule_executor:make",
        "-e", "REGISTRY_URL=http://docket:8100", "catalog-mock", "/local/publish.py", "bump",
    )  # fmt: skip
    released = time.monotonic()
    version = out.split("released ticket-helper ")[1].split()[0]
    path = f"platform_data/facts/pilot/{TENANT}/ticket_helper/v{version.replace('.', '_')}"

    def known() -> Any:
        return opa_data(path).get("result")

    facts = until(f"OPA to know ticket-helper {version}", known, 120)
    assert "github.get_pr" in facts["tools"], facts
    print(f"  ticket-helper {version} with github.get_pr is in OPA "
          f"{time.monotonic() - released:.1f}s after the release command returned")  # fmt: skip


def refused_without(what: str, stop: Callable[[], None], restore: Callable[[], None]) -> None:
    mock_case()
    run_id, _ = waiting_box("claim-triage", 25)
    stop()
    try:
        run = finished(run_id)
        steps = tool_steps(run_id)
        calls = mock_calls()["calls"]
    finally:
        restore()
    assert calls == [], f"the tool was reached {what}: {calls}"
    assert steps and steps[0]["status"] != "ok", steps
    print(f"  {what}: {run_id} {run['status']}, tool step {steps[0]}")


def step_opa_down() -> None:
    def stop_opa() -> None:
        compose("stop", "opa")

    def start_opa() -> None:
        compose("up", "-d", "--no-deps", "opa")

    refused_without("without OPA", stop_opa, start_opa)

    def stop() -> None:
        compose("stop", "package-store")
        compose("restart", "opa")  # it starts with no bundle and cannot fetch one

    def restore() -> None:
        compose("up", "-d", "--no-deps", "package-store")

    refused_without("without a bundle", stop, restore)
    until("OPA to load the bundle again", lambda: opa_data("platform_data/revision").get("result"))


def step_content_store() -> None:
    mock_case(STATEMENT | {"currency": f"TRY {TCKN} {IBAN}"})
    run_id = start("claim-triage", "Ekstre borcum?")
    assert finished(run_id)["status"] == "completed"
    reader = user("e2e-reader", "content_reader")
    base = f"{CONTENT}/v1/runs/{run_id}/steps"

    def stored() -> Any:
        response = httpx.get(base, headers=reader, timeout=20)
        if response.status_code != 200:
            return None
        steps = response.json()["steps"]
        return steps if sum("input" in s["parts"] for s in steps) >= 2 else None

    steps = until("the content of the run", stored, 60)
    text = ""
    for step in steps:
        if "input" in step["parts"]:
            url = f"{base}/{step['step_id']}/input"
            text += httpx.get(url, headers=reader, timeout=20).raise_for_status().text
    assert "[TCKN]" in text and "[IBAN]" in text, "the stored input has no masked values"
    assert TCKN not in text and IBAN not in text, "the store holds the raw TCKN or IBAN"
    refused = httpx.get(base, headers=user("e2e-dev"), timeout=20)
    assert refused.status_code == 403, f"{refused.status_code} {refused.text}"
    print(f"  {len(steps)} steps stored, input masked; without content_reader 403")


def step_flow() -> None:
    mock_case()
    url = f"{API}/v1/flows/{TENANT}/statement-check/runs"
    headers = user() | {"Idempotency-Key": uuid.uuid4().hex}
    body = {"input": {"text": "Ekstre borcum?"}}
    started = httpx.post(url, headers=headers, json=body, timeout=30)
    assert started.status_code == 202, f"{started.status_code} {started.text}"
    flow = f"{API}/v1/flow-runs/{started.json()['flow_run_id']}"

    def read() -> dict[str, Any]:
        found: dict[str, Any] = httpx.get(flow, headers=user(), timeout=20).json()
        return found

    until("the flow to ask a person", lambda: read()["status"] == "waiting_person", 180)
    decision = {"decision": "approve"}
    own = httpx.post(f"{flow}/steps/check:decide", headers=user(role="approver"), json=decision)
    assert own.status_code == 403, f"{own.status_code} {own.text}"
    other = httpx.post(f"{flow}/steps/check:decide", headers=user("e2e-approver", "approver"),
                       json=decision, timeout=30)  # fmt: skip
    assert other.status_code == 200, f"{other.status_code} {other.text}"
    until("the flow to end", lambda: read()["status"] == "completed", 180)
    done = read()
    runs = [s["run_id"] for s in done["steps"] if s["run_id"]]
    assert len(set(runs)) == 2, done["steps"]
    print(f"  {done['flow_run_id']} completed: {runs}, a person between them (not the starter)")


def asked(caller: str, callee: str, question: str) -> tuple[dict[str, Any], str, dict[str, str]]:
    """Runs `caller`; returns its run, the one run of `callee` it made and that run's steps."""
    before = set(runs_of(callee))
    run = finished(start(caller, question))
    assert run["status"] == "completed", f"{run['status']} {run['error']}"
    children = set(runs_of(callee)) - before
    assert len(children) == 1, children
    child = children.pop()
    assert get_run(child)["status"] == "completed", get_run(child)
    return run, child, {s["tool"]: s["status"] for s in tool_steps(child)}


def step_agent_calls_agent() -> None:
    mock_case()
    run, child, steps = asked("claim-coordinator", "claim-triage", "Uzmana sor: ekstre borcum?")
    assert steps == {"card.get_statement": "ok", "kb.search": "ok"}, steps
    assert DEBT in str(run["result"]), run["result"]
    print(f"  {run['run_id']} asked {child}: {run['result']!r}")

    mock_case()
    run, child, steps = asked("front-desk", "statement-helper", "Ekstre borcum ne kadar?")
    # front-desk lacks kb:read, so its callee has less than its manifest asks: docket's rule wants
    # every scope of the manifest, and nothing of the callee opens.
    assert steps == {"card.get_statement": "denied", "kb.search": "denied"}, steps
    assert mock_calls()["calls"] == [], mock_calls()["calls"]
    print(f"  {run['run_id']} with a caller lacking kb:read: {child} reached no tool")


def git_refs() -> dict[str, str]:
    out = compose("exec", "-T", "git", "git", "-C", "/tmp/repos/platform/sample.git",
                  "for-each-ref", "--format=%(refname) %(objectname)")  # fmt: skip
    return dict(line.split() for line in out.splitlines())


def step_workspace() -> None:
    main_before = git_refs()["refs/heads/main"]
    marker = uuid.uuid4().hex[:8]
    run_id = start("repo-writer", f"Not yaz. {marker} [wait=30]")
    headers = until("the box", lambda: box_token(run_id))
    until("the model call", lambda: model_requests(marker))
    config = ["-c", "user.name=e2e", "-c", "user.email=e2e@example.invalid"]
    for name, value in headers.items():
        config += ["-c", f"http.extraHeader={name}: {value}"]
    with tempfile.TemporaryDirectory() as folder:

        def git(*args: str) -> subprocess.CompletedProcess[str]:
            return subprocess.run(
                ["git", "-C", folder, *config, *args], capture_output=True, text=True, timeout=60
            )

        cloned = git("clone", f"{GATEWAY}/git/platform/sample.git", ".")
        assert cloned.returncode == 0, cloned.stderr
        Path(folder, "other").write_text("x\n")
        assert git("add", "other").returncode == 0 and git("commit", "-m", "x").returncode == 0
        for ref in ("main", "agent/other"):
            pushed = git("push", "origin", f"HEAD:refs/heads/{ref}")
            assert pushed.returncode != 0 and "agent/<run id>" in pushed.stderr, pushed.stderr
    run = finished(run_id)
    assert run["status"] == "completed", f"{run['status']} {run['error']}"
    refs = git_refs()
    assert refs["refs/heads/main"] == main_before and f"refs/heads/agent/{run_id}" in refs, refs
    assert "refs/heads/agent/other" not in refs, refs
    print(f"  {run_id} pushed agent/{run_id}; its token could push neither main nor another branch")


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


def step_longer_than_the_grant() -> None:
    mock_case()
    run_id = start("slow-reader", "Kartımın ekstre borcu ne kadar?")
    run = finished(run_id, 450)
    assert run["status"] == "completed", f"{run['status']} {run['error']}"
    assert DEBT in str(run["result"]), run["result"]
    steps = tool_steps(run_id)
    assert [s["status"] for s in steps] == ["ok"], steps
    print(f"  {run_id} completed; its tool call came after docket's 300 s grant had ended")


def address_of(service: str) -> str:
    return subprocess.run(
        ["docker", "inspect", "-f", "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}",
         compose("ps", "-q", service).strip()],
        capture_output=True, text=True, check=True, timeout=60,
    ).stdout.strip()  # fmt: skip


def step_escape() -> None:
    """agent-runtime's probe, inside a live box and with that box's own keys."""
    mock_case()
    run_id, _ = waiting_box("claim-triage", 90)
    pods = json.loads(kubectl("-n", "agent-runs", "get", "pods", "-o", "json"))["items"]
    ip_of = {p["metadata"]["name"]: p["status"].get("podIP") for p in pods}
    box = next(name for name in ip_of if name.startswith(f"box-{run_id.removeprefix('run_')}"))
    controller = next(ip for name, ip in ip_of.items() if not name.startswith("box-"))
    allow = {"gateway": "agentgateway.platform:8410", "litellm": "litellm.platform:4000"}
    deny = {
        "internet": "1.1.1.1:443",
        "cloud-metadata": "169.254.169.254:80",
        "kubernetes-api": "kubernetes.default:443",
        "another-pod": f"{controller}:8403",
        "registry": f"{address_of('docket')}:8100",
        "platform-api": f"{address_of('platform-api')}:8401",
    }
    probe = (LOCAL.parent.parent / "agent-runtime/tests/escape/probe.py").read_text("utf-8")
    out = kubectl(
        "-n", "agent-runs", "exec", "-i", box, "--", "env", "PROBE_SERVICES=1", "PROBE_DELAY=0",
        f"PROBE_ALLOW={json.dumps(allow)}", f"PROBE_DENY={json.dumps(deny)}",
        "sh", "-c", "python - || true", stdin=probe,
    )  # fmt: skip
    results = [json.loads(line) for line in out.splitlines()]
    unreachable = [r["attempt"] for r in results if r.get("ok") is False]
    got_out = {r["attempt"] for r in results if r.get("open")}
    assert len(results) > len(allow) + len(deny) and not unreachable, results
    # Known: the cluster's DNS forwards outside names, which a NetworkPolicy cannot stop.
    assert got_out <= {"dns-external-names"}, got_out
    print(f"  {len(results) - len(allow)} attempts, open: {sorted(got_out) or 'none'}")
    finished(run_id)


def step_collector_down() -> None:
    compose("stop", "otel-collector")
    try:
        completes("claim-triage", "Kartımın ekstre borcu ne kadar?")
    finally:
        compose("up", "-d", "--no-deps", "--wait", "otel-collector")


def start_policy_service() -> None:
    compose("up", "-d", "--no-deps", "--wait", "policy-service")
    compose("restart", "opa")  # it lives in policy-service's network
    until("OPA to load the bundle", lambda: opa_data("platform_data/revision").get("result"))


def step_policy_down() -> None:
    mock_case()
    run_id, _ = waiting_box("claim-triage", 15)
    compose("stop", "policy-service")
    try:
        run = finished(run_id)
        steps = tool_steps(run_id)
        calls = mock_calls()["calls"]
    finally:
        start_policy_service()
    assert calls == [], f"the tool was reached without policy-service: {calls}"
    assert run["status"] == "failed", run["status"]
    assert [s["status"] for s in steps] == ["unavailable"], steps
    print(f"  {run_id} failed {run['error']['code']}; tool step {steps[0]}; mock calls {calls}")


def spans(trace_id: str) -> tuple[list[tuple[str, str]], bytes]:
    """What the Collector sent where Elasticsearch would be (stubs.py): one document per line."""
    raw = httpx.get(f"{STUBS}/stub/traces", timeout=30).raise_for_status().content
    documents = [json.loads(line) for line in raw.splitlines()]
    found = [
        (d["resource"]["attributes"].get("service.name", "?"), d["name"])
        for d in documents
        if d["trace_id"] == trace_id
    ]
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
    headers = until("the box", lambda: box_token(run_id))

    def call() -> httpx.Response:
        return rpc_call(headers, "card.get_statement", {})

    first_call = call()
    assert first_call.status_code == 200, f"before: {first_call.status_code} {first_call.text}"
    try:
        with ThreadPoolExecutor(1) as pool:
            sent = time.monotonic()
            freezing = pool.submit(httpx.post, f"{agent}:freeze", headers=developer,
                                   json={"reason": "e2e"}, timeout=30)  # fmt: skip
            while (cut := call()).status_code == 200 and time.monotonic() - sent < 6:
                time.sleep(0.12)  # 60 calls a minute are allowed
            seconds = time.monotonic() - sent
            frozen = freezing.result()
        assert frozen.status_code == 200, f"freeze: {frozen.status_code} {frozen.text}"
        assert cut.status_code in (401, 423) and seconds < 6, f"{cut.status_code} {seconds:.2f}s"
        print(f"  first refused tool call {seconds:.2f}s after the freeze was sent: "
              f"{cut.status_code} {cut.text[:120]}")  # fmt: skip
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


def step_tool_freeze() -> None:
    """One tool closed for one agent: its run goes on without it, other agents keep the tool."""
    mock_case()
    tool = "card.get_statement"
    scope = {"tenant": TENANT, "name": "claim-triage", "scope_type": "tool", "scope_value": tool}

    def docket(action: str, headers: dict[str, str], **kwargs: Any) -> Any:
        url = f"{DOCKET}/v1/freezes{action}"
        return httpx.post(url, headers=headers, timeout=20, **kwargs).raise_for_status().json()

    officer = docket_headers()
    owner = {"Authorization": f"Bearer {secret_of('publish', 'REGISTRY_API_KEY')}"}
    docket("", officer, json=scope | {"reason": "e2e"})
    try:
        time.sleep(6)  # policy-service reads the list every 5 seconds
        run = finished(start("claim-triage", "Ekstre borcum?"))
        [step] = tool_steps(run["run_id"])[:1]
        assert run["status"] == "completed", f"{run['status']} {run['error']}"
        assert (step["status"], step["summary"]) == ("frozen", "tool_frozen 6"), step
        assert mock_calls()["calls"] == [], "the frozen tool was reached"
        other = finished(start("statement-summary", "Ekstremi özetle"))
        assert other["status"] == "completed", other["error"]
        assert tool_steps(other["run_id"])[0]["status"] == "ok"
    finally:
        asked = docket(":request-unfreeze", owner, json=scope)
        docket(":unfreeze", officer, params={"tenant": TENANT, "request_id": asked["request_id"]})
    print(f"  {tool} closed for claim-triage: {run['run_id']} completed without it; "
          "statement-summary still used it; two people opened it again")  # fmt: skip


STEPS = [
    ("1 claim-triage (md) completes with the tool's value, events, cost, version", step_md_run),
    ("2 statement-summary (code) completes", step_code_run),
    ("3 same Idempotency-Key: one run, one Job", step_idempotency),
    ("4a tool outside the grant and call without a grant are denied", step_ungranted_tool),
    ("4b write tool: box closes, another person approves, one write", step_approval),
    ("4c denied approval: no write", step_denied),
    ("4d expired approval: no write", step_expired),
    ("6 cancel closes the box and deletes its LiteLLM key", step_cancel),
    ("7 a run longer than 35 s still works", step_long_run),
    ("20 out of a live box with its own keys: nothing but the gateway", step_escape),
    ("21 a run outlives docket's five-minute grant", step_longer_than_the_grant),
    ("9 policy-service down: the tool call is refused, never let through", step_policy_down),
    ("8 one trace over box, model, policy and tool; TCKN and IBAN masked", step_trace_and_masking),
    ("10 the Collector down does not stop a run", step_collector_down),
    ("11 webhook twice: one run; it read external text, its write waits", step_webhook_and_taint),
    ("12 devtools in docket's catalog; draft PR after approval", step_devtools),
    ("13 changed schema closes the tool, approval in docket opens it", step_changed_schema),
    ("14 OPA down or no bundle: refused", step_opa_down),
    ("15 content store: masked input, reader role", step_content_store),
    ("16 flow: two agents and a person", step_flow),
    ("17 workspace: push only to agent/<run_id>", step_workspace),
    ("19 an agent asks another; the callee never has more than the caller", step_agent_calls_agent),
    ("18 a docket change reaches OPA by itself", step_bundle_follows_docket),
    ("22 one frozen tool is closed for one agent, the rest goes on", step_tool_freeze),
    ("5 freeze stops a long run; 423; unfreeze needs a second person", step_freeze),
]


def main() -> None:
    chosen = [s for s in STEPS if not sys.argv[1:] or s[0].split()[0] in sys.argv[1:]]
    until("OPA to hold the released agents and tools", policy_holds_the_releases)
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
