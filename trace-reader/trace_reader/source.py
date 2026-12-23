"""Where spans come from: the data stream the Collector writes in Elasticsearch."""

import ssl
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Protocol

import httpx

from trace_reader.errors import ReaderError

PAGE = 500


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


def _span(hit: Mapping[str, Any]) -> Span:
    """A document of the Collector's Elasticsearch exporter (mapping mode otel)."""
    document = hit["_source"]
    start = datetime.fromisoformat(hit["fields"]["@timestamp"][0])
    return Span(
        span_id=document["span_id"],
        start=start,
        end=start + timedelta(microseconds=document.get("duration", 0) / 1000),
        attributes=document.get("attributes") or {},
        service=str(document.get("resource", {}).get("attributes", {}).get("service.name", "")),
        failed=document.get("status", {}).get("code") == "Error",
    )


class ElasticSource:
    def __init__(
        self, url: str, authorization: str, index: str, ca_file: str = "", page: int = PAGE
    ) -> None:
        self._client = httpx.AsyncClient(
            base_url=url,
            headers={"Authorization": authorization},
            verify=ssl.create_default_context(cafile=ca_file) if ca_file else True,
            timeout=30.0,
        )
        self._path, self._page = f"/{index}/_search", page

    async def spans(self, trace_id: str) -> list[Span]:
        query: dict[str, Any] = {
            "query": {"bool": {"filter": [{"term": {"trace_id": trace_id}}]}},
            "sort": [{"@timestamp": "asc"}, {"span_id": "asc"}],
            "size": self._page,
            "fields": [{"field": "@timestamp", "format": "strict_date_optional_time_nanos"}],
            "track_total_hits": False,
        }
        found: dict[str, Span] = {}  # by span id: a retried export may have written one twice
        try:
            while True:
                reply = await self._client.post(
                    self._path,
                    # Half a trace would read as a different run, so it is all or an error.
                    params={"allow_partial_search_results": "false", "ignore_unavailable": "true"},
                    json=query,
                )
                reply.raise_for_status()
                body = reply.json()
                if body["timed_out"]:
                    raise ValueError("search timed out")
                hits = body["hits"]["hits"]
                for hit in hits:
                    span = _span(hit)
                    found[span.span_id] = span
                if len(hits) < self._page:
                    return list(found.values())
                query["search_after"] = hits[-1]["sort"]
        except (httpx.HTTPError, ValueError, KeyError) as exc:
            raise ReaderError(
                503,
                "trace_source_unavailable",
                "Trace kaynağı (Elasticsearch) yanıt vermiyor, trace okunamadı.",
            ) from exc
