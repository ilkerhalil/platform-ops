"""HTTP API and the MCP endpoint, both behind the same token check."""

import os

import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.types import ASGIApp, Receive, Scope, Send

from trace_reader.auth import OidcVerifier
from trace_reader.content import HttpContentStore
from trace_reader.errors import ReaderError
from trace_reader.mcp_tools import mcp_server
from trace_reader.reader import TraceReader
from trace_reader.source import ElasticSource


class Authenticate:
    def __init__(self, app: ASGIApp, verifier: OidcVerifier) -> None:
        self.app, self.verifier = app, verifier

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope["path"] != "/healthz":
            headers = dict(scope["headers"])
            try:
                scope["principal"] = await self.verifier.verify(
                    headers.get(b"authorization", b"").decode("latin-1")
                )
            except ReaderError as exc:
                await JSONResponse(exc.body(), exc.status)(scope, receive, send)
                return
        await self.app(scope, receive, send)


def create_app(reader: TraceReader, verifier: OidcVerifier) -> Starlette:
    server = mcp_server(reader)

    async def healthz(_: Request) -> Response:
        return JSONResponse({"status": "ok"})

    async def read(request: Request) -> Response:
        run_id, number = request.path_params["run_id"], request.path_params.get("number")
        caller = request.scope["principal"]
        try:
            if number is None:
                text = await reader.digest(run_id, caller)
            else:
                text = await reader.step(run_id, number, caller)
        except ReaderError as exc:
            return JSONResponse(exc.body(), exc.status)
        return JSONResponse({"run_id": run_id, "text": text})

    server.custom_route("/healthz", ["GET"])(healthz)
    server.custom_route("/v1/runs/{run_id}/digest", ["GET"])(read)
    server.custom_route("/v1/runs/{run_id}/steps/{number:int}", ["GET"])(read)
    app = server.streamable_http_app()  # MCP at /mcp
    app.add_middleware(Authenticate, verifier=verifier)
    return app


def from_env() -> Starlette:
    env = os.environ
    content_url = env.get("TRACE_CONTENT_URL")
    reader = TraceReader(
        ElasticSource(
            env["TRACE_ELASTIC_URL"],
            env["TRACE_ELASTIC_AUTHORIZATION"],
            env.get("TRACE_ELASTIC_INDEX") or "traces-agents.otel-default",
            env.get("TRACE_ELASTIC_CA_FILE", ""),
        ),
        env["TRACE_PLATFORM_API_URL"],
        HttpContentStore(content_url) if content_url else None,
    )
    verifier = OidcVerifier(
        env["TRACE_OIDC_ISSUER"], env["TRACE_OIDC_AUDIENCE"], env["TRACE_OIDC_JWKS_URL"]
    )
    return create_app(reader, verifier)


def main() -> None:
    uvicorn.run(from_env(), host="0.0.0.0", port=8405)
