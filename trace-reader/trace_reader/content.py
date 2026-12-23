"""Step content, read from the content store (OPS-08) with the caller's own token."""

import re
from typing import Any, Protocol

import httpx

PARTS = ("input", "tools", "output", "arguments", "result")
_REF = re.compile(r"content://(?P<run>[^/]+)/(?P<step>[A-Za-z0-9_.-]+)/(?P<part>[a-z]+)")


class ContentError(Exception):
    """Why a part cannot be shown, in words for the caller."""


class ContentDenied(ContentError):
    """The caller may not read content at all."""


class ContentStore(Protocol):
    async def read(self, ref: str, run_id: str, token: str, reason: str) -> list[Any]:
        """The items behind the ref, in order. Raises ContentError."""
        ...


def parse_ref(ref: str, run_id: str) -> tuple[str, str]:
    """(step_id, part). A ref comes from a span, so it may only point into the run asked for."""
    match = _REF.fullmatch(ref)
    if not match or match["run"] != run_id or match["part"] not in PARTS:
        raise ContentError("içerik adresi geçersiz ya da bu çalışmaya ait değil")
    if set(match["step"]) == {"."}:
        raise ContentError("içerik adresi geçersiz ya da bu çalışmaya ait değil")
    return match["step"], match["part"]


class HttpContentStore:
    def __init__(self, url: str) -> None:
        self._client = httpx.AsyncClient(base_url=url, timeout=15.0)

    async def read(self, ref: str, run_id: str, token: str, reason: str) -> list[Any]:
        step, part = parse_ref(ref, run_id)
        try:
            reply = await self._client.get(
                f"/v1/runs/{run_id}/steps/{step}/{part}",
                headers={"Authorization": f"Bearer {token}", "X-Read-Reason": reason},
            )
            if reply.status_code in (401, 403):
                raise ContentDenied("içerik okuma izni yok")
            if reply.status_code == 404:
                raise ContentError("içerik depoda yok")
            reply.raise_for_status()
            return list(reply.json()["items"])
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
            raise ContentError("içerik deposu yanıt vermiyor") from exc
