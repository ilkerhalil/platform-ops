"""PUT by a box (run_token), GET by a person or service with the role ``content_reader``."""

from __future__ import annotations

import json
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated, Any

from fastapi import FastAPI, Header, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from .auth import READER_ROLE, Invalid, Tokens
from .blobs import Blobs, encode
from .config import Settings
from .index import Conflict, Index

MAX_BODY = 8 * 1024 * 1024
STEP_ID = re.compile(r"[A-Za-z0-9._:-]{1,128}")
PARTS = ("input", "tools", "output", "arguments", "result")


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        self.status, self.code, self.message = status, code, message


def _bearer(header: str | None) -> str:
    scheme, _, token = (header or "").partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise ApiError(401, "missing_token", "a bearer token is required")
    return token


def _check_path(step_id: str, part: str) -> None:
    if not STEP_ID.fullmatch(step_id) or part not in PARTS:
        raise ApiError(404, "not_found", "no such step part")


def create_app(settings: Settings) -> FastAPI:
    tokens = Tokens(settings)
    blobs = Blobs(
        settings.s3_endpoint,
        settings.s3_bucket,
        settings.s3_access_key,
        settings.s3_secret_key,
        settings.keys_dir,
        settings.active_key,
    )
    index = Index(settings.database_url)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        index.init()
        blobs.ensure_bucket()
        yield
        index.close()

    app = FastAPI(lifespan=lifespan)

    @app.exception_handler(ApiError)
    async def error(_: Request, exc: ApiError) -> JSONResponse:
        body = {"code": exc.code, "message": exc.message, "status": exc.status}
        return JSONResponse({"error": body}, exc.status)

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    def reader(
        run_id: str, step: str | None, part: str | None, header: str | None, reason: str | None
    ) -> str:
        """The reader's tenant. Every attempt with a valid token is recorded."""
        try:
            claims = tokens.reader(_bearer(header))
        except Invalid as exc:
            index.log_read(None, None, run_id, step, part, False, reason)
            raise ApiError(401, "invalid_token", "the token is not valid") from exc
        allowed = READER_ROLE in claims["roles"]
        index.log_read(claims["tenant"], claims["sub"], run_id, step, part, allowed, reason)
        if not allowed:
            raise ApiError(403, "forbidden", f"the role {READER_ROLE} is required")
        tenant: str = claims["tenant"]
        return tenant

    @app.get("/v1/runs/{run_id}/steps")
    def list_steps(
        run_id: str,
        authorization: Annotated[str | None, Header()] = None,
        x_read_reason: Annotated[str | None, Header()] = None,
    ) -> dict[str, Any]:
        tenant = reader(run_id, None, None, authorization, x_read_reason)
        steps = index.steps(tenant, run_id)
        if not steps:
            raise ApiError(404, "not_found", "no content for this run")
        return {"steps": steps}

    @app.get("/v1/runs/{run_id}/steps/{step_id}/{part}")
    def read(
        run_id: str,
        step_id: str,
        part: str,
        authorization: Annotated[str | None, Header()] = None,
        x_read_reason: Annotated[str | None, Header()] = None,
    ) -> dict[str, Any]:
        _check_path(step_id, part)
        tenant = reader(run_id, step_id, part, authorization, x_read_reason)
        digests = index.step(tenant, run_id, step_id, part)
        if digests is None:
            raise ApiError(404, "not_found", "no such step part")
        items = {d: json.loads(blobs.get(tenant, d)) for d in set(digests)}
        return {
            "ref": f"content://{run_id}/{step_id}/{part}",
            "items": [items[d] for d in digests],
            "digests": digests,
        }

    def store(claims: dict[str, Any], step_id: str, part: str, raw: bytes) -> list[str]:
        try:
            body = json.loads(raw)
            items, name = body["items"], body["name"]
            if not isinstance(items, list) or not isinstance(name, str) or len(name) > 200:
                raise ValueError
            encoded = [encode(item) for item in items]
        except (ValueError, KeyError, TypeError, RecursionError) as exc:
            raise ApiError(
                400, "invalid_body", 'the body is {"items": [...], "name": "..."}'
            ) from exc
        try:
            return index.write(
                blobs, claims=claims, step_id=step_id, part=part, name=name, items=encoded
            )
        except Conflict as exc:
            raise ApiError(409, "content_differs", "this step part holds other content") from exc

    @app.put("/v1/runs/{run_id}/steps/{step_id}/{part}")
    async def write(
        run_id: str,
        step_id: str,
        part: str,
        request: Request,
        authorization: Annotated[str | None, Header()] = None,
    ) -> dict[str, Any]:
        _check_path(step_id, part)
        try:
            claims = await run_in_threadpool(tokens.run, _bearer(authorization))
        except Invalid as exc:
            raise ApiError(401, "invalid_token", "the run token is not valid") from exc
        if claims["run_id"] != run_id:
            raise ApiError(403, "wrong_run", "a box writes only into its own run")
        raw = bytearray()
        async for chunk in request.stream():
            raw += chunk
            if len(raw) > MAX_BODY:
                raise ApiError(413, "too_large", f"the limit is {MAX_BODY} bytes")
        digests = await run_in_threadpool(store, claims, step_id, part, bytes(raw))
        return {"ref": f"content://{run_id}/{step_id}/{part}", "digests": digests}

    return app
