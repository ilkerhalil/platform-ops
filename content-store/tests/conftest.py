"""Real MinIO and PostgreSQL; the service on a real socket; keys for boxes and readers."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import threading
import time
import uuid
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import httpx
import jwt
import psycopg
import pytest
import uvicorn
from cryptography.hazmat.primitives.asymmetric import ec

from content_store.app import create_app
from content_store.config import Settings

MINIO_IMAGE = (
    "cgr.dev/chainguard/minio"
    "@sha256:bfa661bc333439608b9b8c84e97db9c9129345c03f200de971f75ab80f97f01b"
)
ADMIN_URL = os.environ.get(
    "TEST_POSTGRES_URL", "postgresql://postgres:dev@127.0.0.1:55432/postgres"
)
DATABASE = "platform_ops_f2"
SCHEMA = "content_test"


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@pytest.fixture(scope="session")
def database() -> str:
    with psycopg.connect(ADMIN_URL, autocommit=True) as conn:
        if not conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", (DATABASE,)).fetchone():
            conn.execute(f"CREATE DATABASE {DATABASE}")
    return f"{ADMIN_URL.rsplit('/', 1)[0]}/{DATABASE}?options=-csearch_path%3D{SCHEMA}"


@pytest.fixture(scope="session")
def minio() -> Iterator[str]:
    port = free_port()
    name = f"platform-ops-minio-{port}"
    subprocess.run(
        ["docker", "run", "-d", "--rm", "--name", name, "--memory", "384m"]
        + ["-p", f"127.0.0.1:{port}:9000"]
        + ["-e", "MINIO_ROOT_USER=test", "-e", "MINIO_ROOT_PASSWORD=test-secret"]
        + [MINIO_IMAGE, "server", "/tmp/data"],
        check=True,
        capture_output=True,
    )
    url = f"http://127.0.0.1:{port}"
    try:
        for _ in range(100):
            try:
                if httpx.get(f"{url}/minio/health/live").is_success:
                    break
            except httpx.HTTPError:
                pass
            time.sleep(0.2)
        yield url
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True)


class Issuer:
    """Stands for platform-api's and the corporate identity provider's signing keys."""

    def __init__(self) -> None:
        self.keys = {kid: ec.generate_private_key(ec.SECP256R1()) for kid in ("run", "oidc")}
        keys = self.keys

        class Jwks(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                kid = self.path.strip("/")
                jwk = json.loads(jwt.algorithms.ECAlgorithm.to_jwk(keys[kid].public_key()))
                body = json.dumps({"keys": [jwk | {"kid": kid, "use": "sig"}]}).encode()
                self.send_response(200)
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format: str, *args: object) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Jwks)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def _sign(self, kid: str, claims: dict[str, Any]) -> str:
        return jwt.encode(claims, self.keys[kid], algorithm="ES256", headers={"kid": kid})

    def run_token(self, run_id: str, tenant: str = "acme", version: str = "1.0.0") -> str:
        now = int(time.time())
        return self._sign(
            "run",
            {
                "iss": "platform-api",
                "aud": ["agent-gateway", "platform-api"],
                "sub": "pseudonym",
                "subject_type": "employee",
                "tenant": tenant,
                "agent": "claim-triage",
                "version": version,
                "env": "pilot",
                "run_id": run_id,
                "chain": ["claim-triage"],
                "iat": now,
                "exp": now + 600,
                "jti": uuid.uuid4().hex,
            },
        )

    def reader(self, *roles: str, tenant: str = "acme", sub: str = "ayse") -> dict[str, str]:
        token = self._sign(
            "oidc",
            {
                "iss": "corp",
                "aud": "content",
                "sub": sub,
                "tenant": tenant,
                "roles": list(roles or ["content_reader"]),
                "exp": int(time.time()) + 600,
            },
        )
        return {"Authorization": f"Bearer {token}"}


@pytest.fixture(scope="session")
def issuer() -> Iterator[Issuer]:
    value = Issuer()
    yield value
    value.server.shutdown()


@pytest.fixture
def settings(database: str, minio: str, issuer: Issuer, tmp_path: Path) -> Settings:
    with psycopg.connect(database, autocommit=True) as conn:
        conn.execute(f"DROP SCHEMA IF EXISTS {SCHEMA} CASCADE")
        conn.execute(f"CREATE SCHEMA {SCHEMA}")
    keys = tmp_path / "keys"
    keys.mkdir()
    (keys / "k1.key").write_bytes(os.urandom(32))
    return Settings(
        database_url=database,
        s3_endpoint=minio,
        s3_bucket=f"content-{uuid.uuid4().hex[:12]}",
        s3_access_key="test",
        s3_secret_key="test-secret",
        keys_dir=keys,
        active_key="k1",
        run_jwks_url=f"{issuer.url}/run",
        oidc_jwks_url=f"{issuer.url}/oidc",
        oidc_issuer="corp",
        oidc_audience="content",
    )


@pytest.fixture
def service(settings: Settings) -> Iterator[str]:
    port = free_port()
    server = uvicorn.Server(
        uvicorn.Config(create_app(settings), host="127.0.0.1", port=port, log_level="warning")
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    while not server.started:
        assert thread.is_alive()
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(10)
