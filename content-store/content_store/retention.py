"""Daily: keep every failed, badly rated and new-version run, a sample of the rest.

A run is decided once, after ``grace_days`` (feedback arrives late). Whatever cannot be read
about a run keeps it undecided. ``max_days`` removes everything, kept or not.
"""

from __future__ import annotations

import hashlib
import logging
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import httpx

from .blobs import Blobs
from .index import LOCK, Index

log = logging.getLogger("content_store.retention")
FEEDBACK_LIMIT = 1000


@dataclass(frozen=True)
class Rules:
    sample_ratio: float
    max_days: int
    grace_days: int = 7
    new_version_days: int = 14


class RunFacts:
    """Status and feedback from platform-api, with one service token file per tenant."""

    def __init__(self, url: str, token_dir: Path) -> None:
        self._http = httpx.Client(base_url=url, timeout=20)
        self._tokens = token_dir

    def _get(self, tenant: str, path: str, **params: Any) -> Any:
        token = (self._tokens / tenant).read_text().strip()
        response = self._http.get(path, params=params, headers={"Authorization": f"Bearer {token}"})
        response.raise_for_status()
        return response.json()

    def status(self, tenant: str, run_id: str) -> str:
        status: str = self._get(tenant, f"/v1/runs/{run_id}")["status"]
        return status

    def wrong(self, tenant: str, since: datetime) -> set[str]:
        rows = self._get(
            tenant, "/v1/feedback", label="wrong", since=since.isoformat(), limit=FEEDBACK_LIMIT
        )
        if len(rows) >= FEEDBACK_LIMIT:
            raise RuntimeError("more feedback than one page; nothing can be ruled out")
        return {row["run_id"] for row in rows}


def sampled(run_id: str, ratio: float) -> bool:
    return int(hashlib.sha256(run_id.encode()).hexdigest()[:8], 16) < ratio * 2**32


def decide(index: Index, facts: RunFacts, rules: Rules, now: datetime) -> None:
    with index.tx() as conn:
        rows = conn.execute(
            """SELECT r.tenant, r.run_id, r.first_at,
                      r.first_at < v.first_at + %s AS new_version
                 FROM content_run r JOIN content_version v USING (tenant, agent, version)
                WHERE r.kept IS NULL AND r.first_at < %s""",
            (timedelta(days=rules.new_version_days), now - timedelta(days=rules.grace_days)),
        ).fetchall()
    tenants: defaultdict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        tenants[row["tenant"]].append(row)
    for tenant, runs in tenants.items():
        try:
            wrong = facts.wrong(tenant, min(r["first_at"] for r in runs))
        except (httpx.HTTPError, OSError, RuntimeError, KeyError, ValueError):
            log.exception("feedback of %s cannot be read; its runs stay", tenant)
            continue
        for run in runs:
            run_id = run["run_id"]
            keep = run["new_version"] or run_id in wrong or sampled(run_id, rules.sample_ratio)
            if not keep:
                try:
                    keep = facts.status(tenant, run_id) != "completed"
                except (httpx.HTTPError, OSError, KeyError, ValueError):
                    log.exception("status of %s cannot be read; it stays undecided", run_id)
                    continue
            with index.tx() as conn:
                conn.execute(
                    "UPDATE content_run SET kept = %s WHERE tenant = %s AND run_id = %s",
                    (keep, tenant, run_id),
                )


def purge(index: Index, blobs: Blobs, rules: Rules, now: datetime) -> tuple[int, int]:
    """Removes what is not kept, then every object nothing refers to.

    The bucket is listed, not only the rows just deleted: an object is left without a row when a
    writer fails after the upload, or an earlier deletion failed, and it must not outlive
    ``max_days``.
    """
    with index.pool.connection() as conn:
        # Held until the objects are gone: no writer is between an upload and its row.
        conn.execute("SELECT pg_advisory_lock(%s)", (LOCK,))
        try:
            with conn.transaction():
                runs = conn.execute(
                    "DELETE FROM content_run WHERE kept IS FALSE OR first_at < %s"
                    " RETURNING tenant, run_id",
                    (now - timedelta(days=rules.max_days),),
                ).fetchall()
                for run in runs:
                    conn.execute(
                        "DELETE FROM content_step WHERE tenant = %s AND run_id = %s",
                        (run["tenant"], run["run_id"]),
                    )
                conn.execute(
                    "DELETE FROM content_blob b WHERE NOT EXISTS (SELECT 1 FROM content_step s"
                    " WHERE s.tenant = b.tenant AND s.digests @> ARRAY[b.digest])"
                )
            removed = 0
            for page in blobs.pages():
                orphans = conn.execute(
                    "SELECT o.tenant, o.digest FROM unnest(%s::text[], %s::text[])"
                    " AS o(tenant, digest) WHERE NOT EXISTS (SELECT 1 FROM content_blob b"
                    " WHERE b.tenant = o.tenant AND b.digest = o.digest)",
                    ([t for t, _ in page], [d for _, d in page]),
                ).fetchall()
                for orphan in orphans:
                    blobs.delete(orphan["tenant"], orphan["digest"])
                removed += len(orphans)
        finally:
            conn.execute("SELECT pg_advisory_unlock(%s)", (LOCK,))
    return len(runs), removed
