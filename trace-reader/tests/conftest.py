"""One stub server for everything the reader talks to; Elasticsearch answers are recorded ones."""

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
from trace_reader.source import ElasticSource

RECORDED = Path(__file__).parent / "recorded"
BY_RUN = {s.run_id: s for s in ALL}
BY_TRACE = {s.trace_id: s for s in ALL}
CONTENT = {ref: items for s in ALL for ref, items in s.content.items()}
ISSUER, AUDIENCE = "local-idp", "platform-api"
KEY = ec.generate_private_key(ec.SECP256R1())
INDEX, AUTHORIZATION = "traces-agents.otel-default", "ApiKey c3ludGhldGlj"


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
    searches: int = 0


def _claims(request: Request) -> dict[str, Any]:
    raw = request.headers["authorization"].removeprefix("Bearer ")
    return jwt.decode(raw, KEY.public_key(), algorithms=["ES256"], audience=AUDIENCE)


def stubs(state: Backend) -> Starlette:
    async def jwks(_: Request) -> Response:
        key = json.loads(jwt.algorithms.ECAlgorithm.to_jwk(KEY.public_key()))
        return JSONResponse({"keys": [key | {"kid": "k1", "use": "sig"}]})

    async def search(request: Request) -> Response:
        """Elasticsearch's _search over one recorded trace, with its paging."""
        assert request.path_params["index"] == INDEX
        assert request.headers["authorization"] == AUTHORIZATION
        assert request.query_params["allow_partial_search_results"] == "false"
        if "elastic" in state.down:
            return Response(status_code=503)
        state.searches += 1
        query = await request.json()
        [condition] = query["query"]["bool"]["filter"]
        scenario = BY_TRACE.get(condition["term"]["trace_id"])
        hits = []
        if scenario is not None:
            hits = json.loads((RECORDED / f"{scenario.key}.json").read_text())["hits"]["hits"]
        if after := query.get("search_after"):
            hits = [hit for hit in hits if hit["sort"] > after]
        return JSONResponse({"timed_out": False, "hits": {"hits": hits[: query["size"]]}})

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
            Route("/{index}/_search", search, methods=["POST"]),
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
    _backend.searches = 0
    return _backend


@pytest.fixture(scope="session")
def api(_backend: Backend) -> Iterator[str]:
    reader = TraceReader(
        ElasticSource(_backend.url, AUTHORIZATION, INDEX),
        _backend.url,
        HttpContentStore(_backend.url),
    )
    verifier = OidcVerifier(ISSUER, AUDIENCE, f"{_backend.url}/jwks.json")
    yield from serve(create_app(reader, verifier))
