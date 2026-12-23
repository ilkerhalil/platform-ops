"""Where spans come from. The first source is the public API of Langfuse 3."""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol

import httpx

from trace_reader.errors import ReaderError


@dataclass(frozen=True)
class Span:
    span_id: str
    start: datetime
    end: datetime
    attributes: Mapping[str, Any]
    service: str
    failed: bool


class TraceSource(Protocol):
    async def spans(self, trace_id: str) -> list[Span]:
        """Every span of the trace, empty when the source has none."""
        ...


def _span(observation: Mapping[str, Any]) -> Span:
    metadata = observation.get("metadata") or {}
    resource = metadata.get("resourceAttributes") or {}
    start = datetime.fromisoformat(observation["startTime"])
    return Span(
        span_id=observation["id"],
        start=start,
        end=datetime.fromisoformat(observation["endTime"] or observation["startTime"]),
        attributes=metadata.get("attributes") or {},
        service=str(resource.get("service.name", "")),
        failed=observation.get("level") == "ERROR",
    )


class LangfuseSource:
    def __init__(self, url: str, public_key: str, secret_key: str) -> None:
        self._client = httpx.AsyncClient(base_url=url, auth=(public_key, secret_key), timeout=30.0)

    async def spans(self, trace_id: str) -> list[Span]:
        try:
            reply = await self._client.get(f"/api/public/traces/{trace_id}")
            if reply.status_code == 404:
                return []
            reply.raise_for_status()
            return [_span(item) for item in reply.json()["observations"]]
        except (httpx.HTTPError, ValueError, KeyError) as exc:
            raise ReaderError(
                503, "trace_source_unavailable", "Trace kaynağı yanıt vermiyor."
            ) from exc
