"""One stub server for everything the reader talks to; Langfuse answers are recorded ones."""

import json
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import jwt
import pytest
import uvicorn
from cryptography.hazmat.primitives.asymmetric import ec
from scenarios import ALL, TENANT
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from trace_reader.api import create_app
from trace_reader.auth import OidcVerifier
from trace_reader.content import HttpContentStore
from trace_reader.reader import TraceReader
from trace_reader.source import LangfuseSource

RECORDED = Path(__file__).parent / "recorded"
BY_RUN = {s.run_id: s for s in ALL}
BY_TRACE = {s.trace_id: s for s in ALL}
CONTENT = {ref: items for s in ALL for ref, items in s.content.items()}
ISSUER, AUDIENCE = "local-idp", "platform-api"
KEY = ec.generate_private_key(ec.SECP256R1())


def token(
    tenant: str = TENANT,
    roles: tuple[str, ...] = ("developer", "content_reader"),
    **claims: Any,
) -> str:
    body = {"iss": ISSUER, "aud": AUDIENCE, "sub": "u1", "exp": int(time.time()) + 600}
    body |= {"tenant": tenant, "roles": list(roles)} | claims
    return jwt.encode(body, KEY, algorithm="ES256", headers={"kid": "k1"})


@dataclass
class Backend:
    url: str = ""
    reads: list[tuple[str, str, str]] = field(default_factory=list)  # ref, token, reason
    down: set[str] = field(default_factory=set)


def _claims(request: Request) -> dict[str, Any]:
    raw = request.headers["authorization"].removeprefix("Bearer ")
    return jwt.decode(raw, KEY.public_key(), algorithms=["ES256"], audience=AUDIENCE)


def stubs(state: Backend) -> Starlette:
    async def jwks(_: Request) -> Response:
        key = json.loads(jwt.algorithms.ECAlgorithm.to_jwk(KEY.public_key()))
        return JSONResponse({"keys": [key | {"kid": "k1", "use": "sig"}]})

    async def langfuse(request: Request) -> Response:
        scenario = BY_TRACE.get(request.path_params["trace_id"])
        if "langfuse" in state.down:
            return Response(status_code=500)
        if scenario is None:
            return Response(status_code=404)
        body = (RECORDED / f"{scenario.key}.json").read_bytes()
        return Response(body, media_type="application/json")

    async def run(request: Request) -> Response:
        """platform-api's GET /v1/runs/{run_id}: 404 for another tenant."""
        scenario = BY_RUN.get(request.path_params["run_id"])
        if "platform" in state.down:
            return Response(status_code=500)
        if scenario is None or _claims(request)["tenant"] != TENANT:
            return JSONResponse({"error": {"code": "not_found"}}, 404)
        root = scenario.spans[0]
        return JSONResponse(
            {
                "run_id": scenario.run_id,
                "tenant": TENANT,
                "agent": "claim-triage",
                "version": "1.2.0",
                "status": "failed" if root.error else "completed",
                "error": {"code": root.error} if root.error else None,
                "cost_usd": 0.0123,
                "trace_id": scenario.trace_id,
            }
        )

    async def content(request: Request) -> Response:
        """OPS-08's read endpoint."""
        p = request.path_params
        ref = f"content://{p['run_id']}/{p['step_id']}/{p['part']}"
        if "content" in state.down:
            return Response(status_code=500)
        claims = _claims(request)
        if "content_reader" not in claims["roles"]:
            return JSONResponse({"error": {"code": "forbidden"}}, 403)
        state.reads.append(
            (ref, request.headers["authorization"], request.headers.get("x-read-reason", ""))
        )
        if ref not in CONTENT or claims["tenant"] != TENANT:
            return JSONResponse({"error": {"code": "not_found"}}, 404)
        return JSONResponse({"ref": ref, "items": CONTENT[ref], "digests": []})

    return Starlette(
        routes=[
            Route("/jwks.json", jwks),
            Route("/api/public/traces/{trace_id}", langfuse),
            Route("/v1/runs/{run_id}", run),
            Route("/v1/runs/{run_id}/steps/{step_id}/{part}", content),
        ]
    )


def serve(app: Any) -> Iterator[str]:
    server = uvicorn.Server(uvicorn.Config(app, port=0, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    while not server.started:
        assert thread.is_alive()
        time.sleep(0.01)
    port = server.servers[0].sockets[0].getsockname()[1]
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join()


@pytest.fixture(scope="session")
def _backend() -> Iterator[Backend]:
    state = Backend()
    for url in serve(stubs(state)):
        state.url = url
        yield state


@pytest.fixture
def backend(_backend: Backend) -> Backend:
    _backend.reads.clear()
    _backend.down.clear()
    return _backend


@pytest.fixture(scope="session")
def api(_backend: Backend) -> Iterator[str]:
    reader = TraceReader(
        LangfuseSource(_backend.url, "pk", "sk"), _backend.url, HttpContentStore(_backend.url)
    )
    verifier = OidcVerifier(ISSUER, AUDIENCE, f"{_backend.url}/jwks.json")
    yield from serve(create_app(reader, verifier))
