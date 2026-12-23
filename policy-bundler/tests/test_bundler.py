from __future__ import annotations

import json
import subprocess
import threading
import time
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from conftest import OPA_IMAGE, Registry, free_port, wait_for

from policy_bundler import history
from policy_bundler.config import Settings
from policy_bundler.docket_source import Docket, Rule
from policy_bundler.job import Publisher
from policy_bundler.server import EVENTS, Service
from policy_bundler.store import Store

STORE_IMAGE = (
    "python:3.12-slim@sha256:d348349087e79cfc52b4a3eda389c62ff9cee8f71f01cafb9e0f4e3e7eb70c14"
)


def docker(*args: str, check: bool = True) -> None:
    subprocess.run(["docker", *args], check=check, capture_output=True)


@pytest.fixture
def opa(settings: Settings, opa_keys: tuple[Path, str], tmp_path: Path) -> Iterator[str]:
    """OPA as the contract says (pulls every 5 to 10 s, verifies ES256) and the store it pulls
    from, a static file server like the package store of the local stack."""
    Path(settings.store).mkdir(parents=True, exist_ok=True)
    port = free_port()
    network, server, files = (f"platform-ops-{n}-{port}" for n in ("net", "opa", "store"))
    config = {
        "services": {"store": {"url": f"http://{files}"}},
        "keys": {"policy-bundle": {"algorithm": "ES256", "key": opa_keys[1]}},
        "bundles": {
            "platform": {
                "service": "store",
                "resource": "policy/bundle.tar.gz",
                "signing": {"keyid": "policy-bundle"},
                "polling": {"min_delay_seconds": 5, "max_delay_seconds": 10},
            }
        },
    }
    (tmp_path / "opa.json").write_text(json.dumps(config))
    try:
        docker("network", "create", network)
        docker(
            "run", "-d", "--name", files, "--network", network, "--memory", "64m",
            "-v", f"{settings.store}:/store:ro", STORE_IMAGE,
            "python", "-m", "http.server", "80", "--directory", "/store",
        )  # fmt: skip
        docker(
            "run", "-d", "--name", server, "--network", network, "--memory", "256m",
            "-p", "127.0.0.1::8181", "-v", f"{tmp_path}/opa.json:/config.json:ro",
            OPA_IMAGE, "run", "--server", "--addr", "0.0.0.0:8181", "-c", "/config.json",
        )  # fmt: skip
        # Docker picks the host port: one that is free for this process need not be free for it.
        mapped = subprocess.run(
            ["docker", "port", server, "8181"], check=True, capture_output=True, text=True
        )
        url = f"http://{mapped.stdout.splitlines()[0]}"
        wait_for(lambda: httpx.get(f"{url}/health").is_success)
        yield url
    finally:
        # Shown by pytest when the test fails: why OPA did not take a bundle.
        for name in (server, files):
            print(subprocess.run(["docker", "logs", name], capture_output=True, text=True))
        docker("rm", "-f", server, files, check=False)
        docker("network", "rm", network, check=False)


def decide(opa: str, agent: str, version: str, tool: str, **context: Any) -> dict[str, Any]:
    request = {
        "action": {"operation": "invoke_tool", "tool": tool},
        "subject": {
            "tenant": "acme",
            "agent": agent,
            "version": version,
            "scopes": ["claims:read"],
        },
        "context": {
            "env": "pilot",
            "pilot_group": None,
            "tainted": False,
            "batch_records": 1,
            "approval_ids": [],
        }
        | context,
    }
    body = httpx.post(f"{opa}/v1/data/platform/authz/decision", json={"input": request}).json()
    return body.get("result") or {}


def activated(opa: str, database: str, after: int = 0) -> str:
    """Waits for the two steps one after the other: the bundler has published more than ``after``
    bundles, and OPA has activated the last of them."""
    rows = wait_for(lambda: (found := publications(database))[after:] and found)
    revision: str = rows[-1]["revision"]
    wait_for(lambda: decide(opa, "claim-triage", "1.0.0", "claim.read").get("revision") == revision)
    return revision


def publications(database: str) -> list[dict[str, Any]]:
    with history.connect(database) as conn:
        history.init(conn)
        return conn.execute("SELECT * FROM policy_publication ORDER BY id").fetchall()


def test_published_tool_list_takes_effect_by_itself(
    registry: Registry, settings: Settings, opa: str
) -> None:
    registry.publish("claim-triage", "1.0.0", ["claim.read"])
    service = Service(settings)
    service.start()
    try:
        activated(opa, settings.database_url)
        assert decide(opa, "claim-triage", "1.0.0", "claim.read")["allow"]
        before = decide(opa, "claim-triage", "1.0.0", "claim.list")
        assert not before["allow"]
        assert before["violations"] == [{"rule": 1, "code": "tool_not_allowed"}]
        between = datetime.now(UTC)
        registry.call(
            "PUT",
            "/v1/webhooks/policy-bundler",
            {
                "url": f"http://127.0.0.1:{settings.port}/webhook",
                "secret": settings.webhook_secret,
                "events": list(EVENTS),
            },
        )

        started = time.monotonic()
        registry.publish("claim-triage", "1.1.0", ["claim.read", "claim.list"])
        promoted = time.monotonic()
        # In production a schedule runs `docket deliver-webhooks`.
        registry.deliver_webhooks()
        wait_for(lambda: decide(opa, "claim-triage", "1.1.0", "claim.list").get("allow"))
        total = time.monotonic() - promoted
    finally:
        service.stop()

    rows = publications(settings.database_url)
    webhook = [r for r in rows if r["cause"] == "webhook"]
    assert webhook and webhook[-1]["seconds_since_event"] < 30
    assert total < 30, "with a 30 s timer this only happens through the webhook"
    print(
        f"\npromote->effect {total:.1f} s (publish calls {promoted - started:.1f} s), "
        f"event->bundle in store {webhook[-1]['seconds_since_event']:.1f} s"
    )
    # Which rule applied when.
    with history.connect(settings.database_url) as conn:
        old = history.in_force(conn, between, "acme", "claim-triage")
        new = history.in_force(conn, datetime.now(UTC), "acme", "claim-triage")
    assert [r["version"] for r in old] == ["1.0.0"]
    assert "1.1.0" in [r["version"] for r in new]
    assert "claim.list" not in old[0]["rego"]
    assert old[0]["policy_hash"] == before["policy_hash"]


def test_a_pilot_canary_is_in_force_beside_the_version_it_tries_to_replace(
    registry: Registry, settings: Settings, opa: str
) -> None:
    registry.publish("claim-triage", "1.0.0", ["claim.read"])
    registry.publish("claim-triage", "1.1.0", ["claim.read", "claim.list"], canary=10)
    publisher = Publisher(settings)
    assert publisher.run("start")
    activated(opa, settings.database_url)
    assert decide(opa, "claim-triage", "1.0.0", "claim.read")["allow"]
    assert decide(opa, "claim-triage", "1.1.0", "claim.list")["allow"]
    assert not decide(opa, "claim-triage", "1.0.0", "claim.list")["allow"]
    assert not decide(opa, "claim-triage", "1.2.0", "claim.read")["allow"]
    publisher.close()


def test_broken_set_or_dead_docket_keeps_the_old_bundle(
    registry: Registry, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry.publish("claim-triage", "1.0.0", ["claim.read"])
    publisher = Publisher(settings)
    assert publisher.run("manual") and publisher.ok
    good = Store(settings.store).get()
    real = Docket.rules

    for broken in ("package docket.x\n\nallow if {\n", "package x\n\nallow := true\n"):

        def rules(self: Docket, published: Any, broken: str = broken) -> list[Rule]:
            return real(self, published) + [Rule("acme", "bad", "1.0.0", "pilot", "h", broken)]

        monkeypatch.setattr(Docket, "rules", rules)
        if "allow := true" in broken:
            # A module that opens everything: the generated deny test must catch it. The
            # aggregator alone would call it closed, so ask it to be listed.
            monkeypatch.setattr(
                "policy_bundler.bundle.facts",
                lambda rule: {
                    "subject": {
                        "tenant": rule.tenant,
                        "agent": rule.agent,
                        "version": rule.version,
                    },
                    "policy_hash": "h",
                    "closed": False,
                    "tools": [],
                    "scopes": [],
                    "pilot_groups": [],
                    "sandbox_blocked": [],
                },
            )
        assert not publisher.run("manual")
        assert not publisher.ok
        assert Store(settings.store).get() == good
    monkeypatch.undo()

    registry.stop()
    assert not publisher.run("manual") and not publisher.ok
    assert Store(settings.store).get() == good
    assert len(publications(settings.database_url)) == 1
    publisher.close()


def test_timer_finds_changes_and_restores_the_store(registry: Registry, settings: Settings) -> None:
    registry.publish("claim-triage", "1.0.0", ["claim.read"])
    publisher = Publisher(settings)
    assert publisher.run("start")

    def exports() -> int:
        events = registry.call("GET", "/v1/audit?limit=500")
        return sum(e["action"] == "policy.export" for e in events["events"])

    seen = exports()
    assert not publisher.run("timer")
    assert exports() == seen, "an idle round must not write into docket's audit log"
    registry.publish("claim-triage", "1.1.0", ["claim.read", "claim.list"])
    assert publisher.run("timer")

    path = Path(settings.store) / "policy" / "bundle.tar.gz"
    path.write_bytes(b"tampered")
    assert publisher.run("timer") and path.read_bytes() != b"tampered"
    path.unlink()
    assert publisher.run("timer") and path.is_file()
    publisher.close()


def test_two_publishers_publish_once(registry: Registry, settings: Settings) -> None:
    registry.publish("claim-triage", "1.0.0", ["claim.read"])
    publishers = [Publisher(settings), Publisher(settings)]
    results: list[bool] = []
    threads = [
        threading.Thread(target=lambda p=p: results.append(p.run("start"))) for p in publishers
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(results) == [False, True] and all(p.ok for p in publishers)
    assert len(publications(settings.database_url)) == 1


def test_opa_refuses_a_bundle_signed_by_someone_else(
    registry: Registry, settings: Settings, opa: str, tmp_path: Path
) -> None:
    registry.publish("claim-triage", "1.0.0", ["claim.read"])
    publisher = Publisher(settings)
    assert publisher.run("start")
    activated(opa, settings.database_url)
    assert decide(opa, "claim-triage", "1.0.0", "claim.read")["allow"]

    other = tmp_path / "other.pem"
    subprocess.run(
        ["openssl", "ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", str(other)],
        check=True,
    )
    registry.publish("claim-triage", "1.1.0", ["claim.read", "claim.list"])
    forged = Publisher(replace(settings, signing_key=other))
    assert forged.run("start")
    time.sleep(12)  # longer than one polling round
    assert decide(opa, "claim-triage", "1.0.0", "claim.read")["allow"]
    assert not decide(opa, "claim-triage", "1.1.0", "claim.list").get("allow")


def test_webhook_needs_docket_signature(registry: Registry, settings: Settings) -> None:
    service = Service(settings)
    service.start()
    url = f"http://127.0.0.1:{settings.port}"
    try:
        forged = {"ts": datetime.now(UTC).isoformat()}
        for headers in ({}, {"X-Registry-Signature": "sha256:00"}):
            response = httpx.post(f"{url}/webhook", json=forged, headers=headers)
            assert response.status_code == 401
        wait_for(lambda: "policy_bundle_build_ok 1" in httpx.get(f"{url}/metrics").text)
        registry.stop()
        service.publisher.run("manual")
        assert "policy_bundle_build_ok 0" in httpx.get(f"{url}/metrics").text
    finally:
        service.stop()


def test_an_approval_reaches_opa_and_so_does_its_withdrawal(
    registry: Registry, settings: Settings, opa: str
) -> None:
    registry.publish("claim-triage", "1.0.0", ["claim.read"])
    registry.call(
        "PUT",
        "/v1/webhooks/policy-bundler",
        {
            "url": f"http://127.0.0.1:{settings.port}/webhook",
            "secret": settings.webhook_secret,
            "events": list(EVENTS),
        },
    )

    def approved() -> object:
        url = f"{opa}/v1/data/platform_data/tools/acme"
        return httpx.get(url, timeout=2).json().get("result", {}).get("claim.read", "no bundle")

    service = Service(settings)
    service.start()
    try:
        wait_for(lambda: approved() is None)
        schema_hash = "sha256:" + "a" * 64
        entry = {"owner": "ops", "required_scopes": ["claims:read"]}

        started = time.monotonic()
        registry.call("PUT", "/v1/catalogs/tools/claim.read", entry | {"schema_hash": schema_hash})
        registry.deliver_webhooks()
        wait_for(lambda: approved() == schema_hash)
        opened = time.monotonic() - started
        started = time.monotonic()
        registry.call("DELETE", "/v1/catalogs/tools/claim.read/approval")
        registry.deliver_webhooks()
        wait_for(lambda: approved() is None)
        closed = time.monotonic() - started
    finally:
        service.stop()

    assert max(opened, closed) < 30, "with a 30 s timer this only happens through the webhook"
    print(f"\napproval->effect {opened:.1f} s, withdrawal->effect {closed:.1f} s")


def test_the_timer_alone_picks_up_an_approval(registry: Registry, settings: Settings) -> None:
    registry.publish("claim-triage", "1.0.0", ["claim.read"])
    publisher = Publisher(settings)
    assert publisher.run("start")
    assert not publisher.run("timer")
    entry = {"owner": "ops", "required_scopes": ["claims:read"]}
    entry["schema_hash"] = "sha256:" + "b" * 64
    registry.call("PUT", "/v1/catalogs/tools/claim.read", entry)
    assert publisher.run("timer")
    publisher.close()
