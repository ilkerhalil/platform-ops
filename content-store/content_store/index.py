"""PostgreSQL: which step saw which items in which order, who read them, what may go."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import psycopg
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from .blobs import Blobs

SCHEMA = """
CREATE TABLE IF NOT EXISTS content_run (
    tenant TEXT NOT NULL,
    run_id TEXT NOT NULL,
    agent TEXT NOT NULL,
    version TEXT NOT NULL,
    first_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    kept BOOLEAN,  -- NULL until retention has decided
    PRIMARY KEY (tenant, run_id)
);
CREATE TABLE IF NOT EXISTS content_version (
    tenant TEXT NOT NULL,
    agent TEXT NOT NULL,
    version TEXT NOT NULL,
    first_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (tenant, agent, version)
);
CREATE TABLE IF NOT EXISTS content_step (
    seq BIGSERIAL,
    tenant TEXT NOT NULL,
    run_id TEXT NOT NULL,
    step_id TEXT NOT NULL,
    part TEXT NOT NULL,
    name TEXT NOT NULL,
    digests TEXT[] NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (tenant, run_id, step_id, part)
);
CREATE INDEX IF NOT EXISTS content_step_digests ON content_step USING gin (digests);
CREATE TABLE IF NOT EXISTS content_blob (
    tenant TEXT NOT NULL,
    digest TEXT NOT NULL,
    size INTEGER NOT NULL,
    PRIMARY KEY (tenant, digest)
);
CREATE TABLE IF NOT EXISTS content_read (
    id BIGSERIAL PRIMARY KEY,
    at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    tenant TEXT,
    reader TEXT,
    run_id TEXT NOT NULL,
    step_id TEXT,
    part TEXT,
    allowed BOOLEAN NOT NULL,
    reason TEXT
);
"""
LOCK = 0x636F6E  # writers share it, the deletion of objects takes it alone


class Conflict(Exception):
    """The step part already holds other content."""


class Index:
    def __init__(self, url: str) -> None:
        self.pool: ConnectionPool[psycopg.Connection[dict[str, Any]]] = ConnectionPool(
            url,
            kwargs={"row_factory": dict_row, "autocommit": True},
            min_size=1,
            max_size=10,
            open=True,
        )

    def init(self) -> None:
        with self.tx() as conn:
            conn.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK,))
            conn.execute(SCHEMA)

    @contextmanager
    def tx(self) -> Iterator[psycopg.Connection[dict[str, Any]]]:
        with self.pool.connection() as conn, conn.transaction():
            yield conn

    def close(self) -> None:
        self.pool.close()

    def write(
        self,
        blobs: Blobs,
        *,
        claims: dict[str, Any],
        step_id: str,
        part: str,
        name: str,
        items: list[tuple[str, bytes]],
    ) -> list[str]:
        tenant, run_id = claims["tenant"], claims["run_id"]
        digests = [digest for digest, _ in items]
        key = (tenant, run_id, step_id, part)
        with self.tx() as conn:
            conn.execute("SELECT pg_advisory_xact_lock_shared(%s)", (LOCK,))
            inserted = conn.execute(
                "INSERT INTO content_step (tenant, run_id, step_id, part, name, digests)"
                " VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING RETURNING seq",
                (*key, name, digests),
            ).fetchone()
            if not inserted:
                row = conn.execute(
                    "SELECT digests FROM content_step"
                    " WHERE (tenant, run_id, step_id, part) = (%s, %s, %s, %s)",
                    key,
                ).fetchone()
                if not row or row["digests"] != digests:
                    raise Conflict
                return digests
            conn.execute(
                "INSERT INTO content_run (tenant, run_id, agent, version) VALUES (%s, %s, %s, %s)"
                " ON CONFLICT DO NOTHING",
                (tenant, run_id, claims["agent"], claims["version"]),
            )
            conn.execute(
                "INSERT INTO content_version (tenant, agent, version) VALUES (%s, %s, %s)"
                " ON CONFLICT DO NOTHING",
                (tenant, claims["agent"], claims["version"]),
            )
            # Sorted, so that two writers cannot deadlock. A second writer of the same digest
            # waits here until the first has put the object and committed.
            for digest, data in sorted(dict(items).items()):
                new = conn.execute(
                    "INSERT INTO content_blob VALUES (%s, %s, %s)"
                    " ON CONFLICT DO NOTHING RETURNING digest",
                    (tenant, digest, len(data)),
                ).fetchone()
                if new:
                    blobs.put(tenant, digest, data)
        return digests

    def step(self, tenant: str, run_id: str, step_id: str, part: str) -> list[str] | None:
        with self.tx() as conn:
            row = conn.execute(
                "SELECT digests FROM content_step"
                " WHERE (tenant, run_id, step_id, part) = (%s, %s, %s, %s)",
                (tenant, run_id, step_id, part),
            ).fetchone()
        return list(row["digests"]) if row else None

    def steps(self, tenant: str, run_id: str) -> list[dict[str, Any]]:
        with self.tx() as conn:
            rows = conn.execute(
                "SELECT step_id, part, name, created_at FROM content_step"
                " WHERE tenant = %s AND run_id = %s ORDER BY seq",
                (tenant, run_id),
            ).fetchall()
        steps: dict[str, dict[str, Any]] = {}
        for row in rows:
            step = steps.setdefault(
                row["step_id"],
                {
                    "step_id": row["step_id"],
                    "kind": "tool" if row["part"] in ("arguments", "result") else "model",
                    "name": row["name"],
                    "parts": [],
                    "created_at": row["created_at"].isoformat(),
                },
            )
            step["parts"].append(row["part"])
        return list(steps.values())

    def log_read(
        self,
        tenant: str | None,
        reader: str | None,
        run_id: str,
        step_id: str | None,
        part: str | None,
        allowed: bool,
        reason: str | None,
    ) -> None:
        with self.tx() as conn:
            conn.execute(
                "INSERT INTO content_read (tenant, reader, run_id, step_id, part, allowed, reason)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s)",
                (tenant, reader, run_id, step_id, part, allowed, reason),
            )
