from __future__ import annotations

import json
import threading
import uuid
from typing import Any

import boto3
import httpx
import psycopg
from conftest import Issuer
from platform_content_client import ContentClient, Part
from platform_contracts import mask_value

from content_store.app import MAX_BODY
from content_store.config import Settings


def run_id() -> str:
    return f"run_{uuid.uuid4().hex}"


def client(service: str, issuer: Issuer, run: str, tenant: str = "acme") -> ContentClient:
    """The box client; the gateway's ``/content`` prefix is what it strips."""
    value = ContentClient(service, run, issuer.run_token(run, tenant))
    value._http.base_url = httpx.URL(service)
    return value


def objects(settings: Settings) -> dict[str, bytes]:
    s3 = boto3.client(
        "s3",
        endpoint_url=settings.s3_endpoint,
        aws_access_key_id=settings.s3_access_key,
        aws_secret_access_key=settings.s3_secret_key,
        region_name="us-east-1",
    )
    listed = s3.list_objects_v2(Bucket=settings.s3_bucket).get("Contents", [])
    return {
        o["Key"]: s3.get_object(Bucket=settings.s3_bucket, Key=o["Key"])["Body"].read()
        for o in listed
    }


def reads(settings: Settings) -> list[tuple[Any, ...]]:
    with psycopg.connect(settings.database_url) as conn:
        return conn.execute(
            "SELECT reader, step_id, part, allowed, reason FROM content_read ORDER BY id"
        ).fetchall()


HISTORY = [
    {"role": "system", "content": "Sen bir hasar asistanısın."},
    {"role": "user", "content": "TCKN 10000000146, IBAN TR330006100519786457841326"},
    {"role": "assistant", "content": None, "tool_calls": [{"id": "c1", "name": "claim.read"}]},
    {"role": "tool", "tool_call_id": "c1", "content": "telefon 0532 123 45 67", "token": "s3cret"},
]


def test_the_input_of_each_call_is_rebuilt_and_stored_once(
    service: str, issuer: Issuer, settings: Settings
) -> None:
    run = run_id()
    box = client(service, issuer, run)
    first = box.put("call-1", "input", HISTORY[:2], "small")
    box.put("call-2", "input", HISTORY, "small")
    # The history was summarised: the third call saw something else, not "more".
    summary = [HISTORY[0], {"role": "user", "content": "özet"}, HISTORY[1], HISTORY[1]]
    box.put("call-3", "input", summary, "small")
    box.put("c1", "result", [{"claim": 7}], "claim.read")

    assert first == f"content://{run}/call-1/input"
    for step, sent in (("call-1", HISTORY[:2]), ("call-2", HISTORY), ("call-3", summary)):
        body = httpx.get(f"{service}/v1/runs/{run}/steps/{step}/input", headers=issuer.reader())
        # "Exactly" means: exactly what was sent, after masking.
        assert body.json()["items"] == mask_value(sent)
        assert len(body.json()["digests"]) == len(sent)

    stored = objects(settings)
    assert len(stored) == len(HISTORY) + 2, "4 messages, the summary and one tool result, once"
    for data in stored.values():
        assert b"asistan" not in data and b"claim.read" not in data, "encrypted"
    everything = json.dumps(
        httpx.get(f"{service}/v1/runs/{run}/steps/call-2/input", headers=issuer.reader()).json()
    )
    for secret in ("10000000146", "TR330006100519786457841326", "532 123", "s3cret"):
        assert secret not in everything
    steps = httpx.get(f"{service}/v1/runs/{run}/steps", headers=issuer.reader()).json()["steps"]
    assert [(s["step_id"], s["kind"], s["name"]) for s in steps] == [
        ("call-1", "model", "small"),
        ("call-2", "model", "small"),
        ("call-3", "model", "small"),
        ("c1", "tool", "claim.read"),
    ]


def test_reading_needs_its_own_role_and_is_recorded(
    service: str, issuer: Issuer, settings: Settings
) -> None:
    run = run_id()
    client(service, issuer, run).put("call-1", "input", HISTORY, "small")
    url = f"{service}/v1/runs/{run}/steps/call-1/input"
    box_token = {"Authorization": f"Bearer {issuer.run_token(run)}"}

    assert httpx.get(url).status_code == 401
    assert httpx.get(url, headers=box_token).status_code == 401
    other = issuer.reader("security", "developer", sub="veli")
    assert httpx.get(url, headers=other).status_code == 403
    assert httpx.get(f"{service}/v1/runs/{run}/steps", headers=other).status_code == 403
    assert httpx.get(url, headers=issuer.reader(tenant="other")).status_code == 404
    reason = issuer.reader() | {"X-Read-Reason": "INC-1"}
    assert httpx.get(url, headers=reason).status_code == 200

    log = reads(settings)
    assert (None, "call-1", "input", False, None) in log
    assert ("veli", "call-1", "input", False, None) in log
    assert log[-1] == ("ayse", "call-1", "input", True, "INC-1")
    assert len(log) == 5  # a request without any token names nobody


def test_a_box_writes_only_its_own_run_and_cannot_rewrite(service: str, issuer: Issuer) -> None:
    run = run_id()
    url = f"{service}/v1/runs/{run}/steps/call-1/input"
    auth = {"Authorization": f"Bearer {issuer.run_token(run)}"}
    body = {"items": ["a"], "name": "small"}

    def put(target: str = url, headers: dict[str, str] = auth, **kwargs: Any) -> int:
        kwargs = kwargs or {"json": body}
        return httpx.put(target, headers=headers, **kwargs).status_code

    assert put() == 200
    assert put() == 200
    assert put(json={"items": ["b"], "name": "small"}) == 409
    assert put(headers={}) == 401
    assert put(headers=issuer.reader()) == 401
    assert put(f"{service}/v1/runs/{run_id()}/steps/call-1/input") == 403
    assert put(f"{service}/v1/runs/{run}/steps/call-1/secrets") == 404
    assert put(json={"items": "a"}) == 400
    assert put(content=b" " * (MAX_BODY + 1)) == 413


def test_concurrent_writers_store_one_object(
    service: str, issuer: Issuer, settings: Settings
) -> None:
    shared = [{"role": "system", "content": "same for everyone " * 100}]
    errors: list[Exception] = []

    def write(extra: int) -> None:
        run = run_id()
        parts: tuple[Part, ...] = ("input", "output")
        try:
            box = client(service, issuer, run)
            for part in parts:
                box.put("call-1", part, shared + [f"message {extra % 3}"], "small")
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=write, args=(i,)) for i in range(20)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert not errors
    assert len(objects(settings)) == 4


def test_two_tenants_do_not_share_objects(service: str, issuer: Issuer, settings: Settings) -> None:
    for tenant in ("acme", "other"):
        client(service, issuer, run_id(), tenant).put("c", "input", ["same"], "small")
    assert sorted(k.split("/")[0] for k in objects(settings)) == ["acme", "other"]
