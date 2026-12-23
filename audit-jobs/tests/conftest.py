"""A real docket (server and CLI) on a real PostgreSQL."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import psycopg
import pytest

ADMIN_URL = os.environ.get(
    "TEST_POSTGRES_URL", "postgresql://postgres:dev@127.0.0.1:55432/postgres"
)
DATABASE = "platform_ops_f2"
SCHEMA = "audit_test"
KEY = "test-audit-key"


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


class Registry:
    def __init__(self, directory: Path) -> None:
        self.database = f"{ADMIN_URL.rsplit('/', 1)[0]}/{DATABASE}"
        url = f"{self.database}?options=-csearch_path%3D{SCHEMA}"
        port = free_port()
        self.url = f"http://127.0.0.1:{port}"
        self.env = {
            "REGISTRY_ENV_FILE": "",
            "DATABASE_URL": url,
            "REGISTRY_SIGNING_KEY": "test-signing-key",
            "ARTIFACT_DIR": str(directory / "artifacts"),
            "REGISTRY_API_KEYS": json.dumps(
                {
                    KEY: {
                        "actor": "test",
                        "roles": ["security", "publisher", "runtime"],
                        "tenants": ["*"],
                    }
                }
            ),
        }
        with psycopg.connect(ADMIN_URL, autocommit=True) as conn:
            exists = "SELECT 1 FROM pg_database WHERE datname = %s"
            if not conn.execute(exists, (DATABASE,)).fetchone():
                conn.execute(f"CREATE DATABASE {DATABASE}")
        with psycopg.connect(self.database, autocommit=True) as conn:
            conn.execute(f"DROP SCHEMA IF EXISTS {SCHEMA} CASCADE")
            conn.execute(f"CREATE SCHEMA {SCHEMA}")
        env = os.environ | self.env
        subprocess.run(
            [sys.executable, "-m", "agent_registry.cli", "init-db"],
            env=env,
            cwd=directory,
            check=True,
            capture_output=True,
        )
        self.process = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "agent_registry.api:app", "--port", str(port)],
            env=env,
            cwd=directory,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        self.http = httpx.Client(
            base_url=self.url, headers={"Authorization": f"Bearer {KEY}"}, timeout=20
        )
        deadline = time.monotonic() + 30
        while True:
            try:
                self.http.get("/healthz").raise_for_status()
                break
            except httpx.HTTPError:
                assert time.monotonic() < deadline, "docket did not start"
                time.sleep(0.1)

    def call(self, method: str, path: str, body: Any = None, ok: tuple[int, ...] = (200, 201)):
        response = self.http.request(method, path, json=body)
        assert response.status_code in ok, f"{method} {path}: {response.text}"
        return response.json()

    def publish(self, name: str, version: str, package_digest: str) -> None:
        self.call(
            "PUT", "/v1/catalogs/teams/ops", {"on_call": "ops", "allowed_scopes": ["claims:read"]}
        )
        model = {"provider": "internal", "version": "1", "released_at": "2026-09-01"}
        self.call("PUT", "/v1/catalogs/models/small", model)
        tool = {"owner": "ops", "kind": "read", "required_scopes": ["claims:read"]}
        self.call("PUT", "/v1/catalogs/tools/claim.read", tool)
        agent = {
            "name": name,
            "tenant": "acme",
            "owner_team": "ops",
            "purpose": "synthetic test agent",
        }
        self.call("POST", "/v1/agents", agent, ok=(201, 409))
        base = f"/v1/agents/acme/{name}/versions"
        manifest = {
            "agent": name,
            "version": version,
            "owner": "ops",
            "tenant": "acme",
            "purpose": "synthetic test agent",
            "model_policy": {
                "primary": "small",
                "budget_usd_per_task": 0.01,
                "max_latency_p95_ms": 2000,
            },
            "tools": ["claim.read"],
            "data_scopes": ["claims:read"],
            "evals": {"suite": "s", "min_success_rate": 0.9, "must_pass": ["core"]},
            "sla": {"availability": 99.0, "fallback": "queue"},
            "package_digest": package_digest,
        }
        self.call("POST", base, {"manifest": manifest})
        now = datetime.now(UTC)
        evidence = {
            "suite": "s",
            "success_rate": 1.0,
            "total_cases": 10,
            "dataset_hash": "sha256:" + uuid.uuid4().hex * 2,
            "harness_version": "test",
            "started_at": (now - timedelta(minutes=1)).isoformat(),
            "finished_at": now.isoformat(),
            "package_digest": package_digest,
            "suites": {"core": {"passed": True, "success_rate": 1.0, "total_cases": 10}},
        }
        self.call("POST", f"{base}/{version}:validate", evidence)
        self.call("POST", f"{base}/{version}:promote", {"env": "pilot"})

    def close(self) -> None:
        self.process.terminate()
        self.process.wait(10)


@pytest.fixture
def registry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Registry]:
    value = Registry(tmp_path)
    # The jobs run the docket CLI in this environment.
    for name, text in value.env.items():
        monkeypatch.setenv(name, text)
    monkeypatch.chdir(tmp_path)
    yield value
    value.close()
