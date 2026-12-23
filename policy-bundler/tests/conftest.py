"""A real docket (agent-registry) on a real PostgreSQL, and the real OPA image."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import uuid
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import psycopg
import pytest
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from policy_bundler.config import Settings

OPA_IMAGE = (
    "openpolicyagent/opa:1.10.1-static"
    "@sha256:e1f196b5316301785d5251543c9d0f3f6c83ce6ac23263b494730427fa80e248"
)
REGISTRY_SRC = Path(__file__).parents[3] / "agent-registry" / "src"
ADMIN_URL = os.environ.get(
    "TEST_POSTGRES_URL", "postgresql://postgres:dev@127.0.0.1:55432/postgres"
)
DATABASE = "platform_ops_f2"
DATABASE_URL = ADMIN_URL.rsplit("/", 1)[0] + "/" + DATABASE
KEY = "test-bundler-key"
WEBHOOK_SECRET = "test-webhook-secret-0123"


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def wait_for[T](probe: Callable[[], T], seconds: float = 30) -> T:
    deadline = time.monotonic() + seconds
    while True:
        try:
            if value := probe():
                return value
        except httpx.HTTPError:
            pass
        assert time.monotonic() < deadline, "condition not reached"
        time.sleep(0.1)


@pytest.fixture(scope="session")
def database() -> str:
    with psycopg.connect(ADMIN_URL, autocommit=True) as conn:
        if not conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", (DATABASE,)).fetchone():
            conn.execute(f"CREATE DATABASE {DATABASE}")
    return DATABASE_URL


@pytest.fixture(scope="session")
def opa_keys(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, str]:
    key = ec.generate_private_key(ec.SECP256R1())
    path = tmp_path_factory.mktemp("keys") / "bundle.pem"
    path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    public = key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    return path, public.decode()


@pytest.fixture(scope="session")
def opa_command(tmp_path_factory: pytest.TempPathFactory) -> str:
    """The `opa` binary of the pinned image; the bundler calls it like a local one."""
    base = tmp_path_factory.getbasetemp()
    script = base / "opa"
    script.write_text(
        "#!/bin/sh\n"
        f'exec docker run --rm --memory 256m --name platform-ops-opa-$$ -u {os.getuid()} -w "$PWD" '
        f'-v {base}:{base} -v {tempfile.gettempdir()}:{tempfile.gettempdir()} {OPA_IMAGE} "$@"\n'
    )
    script.chmod(0o755)
    return str(script)


class Registry:
    """docket as a subprocess, and what a security officer and a publisher do with it."""

    def __init__(self, directory: Path) -> None:
        self.port = free_port()
        self.url = f"http://127.0.0.1:{self.port}"
        self.env = os.environ | {
            "PYTHONPATH": str(REGISTRY_SRC),
            "PYTHONDONTWRITEBYTECODE": "1",
            "REGISTRY_ENV_FILE": "",
            "DATABASE_URL": DATABASE_URL,
            "REGISTRY_SIGNING_KEY": "test-signing-key",
            "REGISTRY_WEBHOOK_KEY": Fernet.generate_key().decode(),
            "ARTIFACT_DIR": str(directory / "artifacts"),
            "REGISTRY_API_KEYS": json.dumps(
                {KEY: {"actor": "test", "roles": ["security", "publisher"], "tenants": ["*"]}}
            ),
        }
        self.directory = directory
        self.http = httpx.Client(
            base_url=self.url, headers={"Authorization": f"Bearer {KEY}"}, timeout=20
        )
        self.process: subprocess.Popen[bytes] | None = None

    def _cli(self, *args: str) -> None:
        subprocess.run(
            [sys.executable, "-m", "agent_registry.cli", *args],
            env=self.env,
            cwd=self.directory,
            check=True,
            capture_output=True,
        )

    def start(self) -> None:
        self._cli("init-db")
        self.process = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "agent_registry.api:app", "--port", str(self.port)],
            env=self.env,
            cwd=self.directory,
            stdout=subprocess.DEVNULL,
            stderr=(self.directory / "docket.log").open("ab"),
        )
        wait_for(lambda: self.http.get("/healthz").is_success)

    def stop(self) -> None:
        if self.process:
            self.process.terminate()
            self.process.wait(10)
            self.process = None

    def deliver_webhooks(self) -> None:
        self._cli("deliver-webhooks")

    def call(self, method: str, path: str, body: Any = None, ok: tuple[int, ...] = (200, 201)):
        response = self.http.request(method, path, json=body)
        assert response.status_code in ok, f"{method} {path}: {response.text}"
        return response.json()

    def publish(
        self,
        name: str,
        version: str,
        tools: list[str],
        tenant: str = "acme",
        canary: int = 0,
        **manifest: Any,
    ) -> None:
        """Register, validate and promote a version to pilot, as a canary if asked."""
        self.call(
            "PUT", "/v1/catalogs/teams/ops", {"on_call": "ops", "allowed_scopes": ["claims:read"]}
        )
        model = {"provider": "internal", "version": "1", "released_at": "2026-09-01"}
        self.call("PUT", "/v1/catalogs/models/small", model)
        for tool in tools:
            entry = {"owner": "ops", "kind": "read", "required_scopes": ["claims:read"]}
            self.call("PUT", f"/v1/catalogs/tools/{tool}", entry)
        agent = {
            "name": name,
            "tenant": tenant,
            "owner_team": "ops",
            "purpose": "synthetic test agent",
        }
        self.call("POST", "/v1/agents", agent, ok=(201, 409))
        base = f"/v1/agents/{tenant}/{name}/versions"
        full = {
            "agent": name,
            "version": version,
            "owner": "ops",
            "tenant": tenant,
            "purpose": "synthetic test agent",
            "model_policy": {
                "primary": "small",
                "budget_usd_per_task": 0.01,
                "max_latency_p95_ms": 2000,
            },
            "tools": tools,
            "data_scopes": ["claims:read"],
            "evals": {"suite": "s", "min_success_rate": 0.9, "must_pass": ["core"]},
            "sla": {"availability": 99.0, "fallback": "queue"},
        } | manifest
        self.call("POST", base, {"manifest": full})
        now = datetime.now(UTC)
        evidence = {
            "suite": "s",
            "success_rate": 1.0,
            "total_cases": 10,
            "dataset_hash": "sha256:" + uuid.uuid4().hex * 2,
            "harness_version": "test",
            "started_at": (now - timedelta(minutes=1)).isoformat(),
            "finished_at": now.isoformat(),
            "suites": {"core": {"passed": True, "success_rate": 1.0, "total_cases": 10}},
        }
        self.call("POST", f"{base}/{version}:validate", evidence)
        self.call("POST", f"{base}/{version}:promote", {"env": "pilot", "canary_weight": canary})


@pytest.fixture
def registry(database: str, tmp_path: Path) -> Iterator[Registry]:
    with psycopg.connect(database, autocommit=True) as conn:
        conn.execute("DROP SCHEMA public CASCADE")
        conn.execute("CREATE SCHEMA public")
    server = Registry(tmp_path)
    server.start()
    yield server
    server.stop()


@pytest.fixture
def settings(
    registry: Registry, database: str, tmp_path: Path, opa_keys: tuple[Path, str], opa_command: str
) -> Settings:
    return Settings(
        docket_url=registry.url,
        docket_key=KEY,
        database_url=database,
        store=str(tmp_path / "store"),
        signing_key=opa_keys[0],
        webhook_secret=WEBHOOK_SECRET,
        envs=("pilot",),
        interval_seconds=30,
        refresh_seconds=600,
        opa=opa_command,
        port=free_port(),
    )
