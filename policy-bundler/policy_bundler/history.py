"""Which rules applied when. Append only."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any

import psycopg
from psycopg.rows import dict_row

from .docket_source import Rule

SCHEMA = """
CREATE TABLE IF NOT EXISTS policy_publication (
    id            BIGSERIAL PRIMARY KEY,
    published_at  TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    revision      TEXT NOT NULL,
    bundle_sha256 TEXT NOT NULL,
    cause         TEXT NOT NULL,
    seconds_since_event DOUBLE PRECISION
);
CREATE TABLE IF NOT EXISTS policy_text (
    policy_hash TEXT PRIMARY KEY,
    rego        TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS policy_entry (
    publication_id BIGINT NOT NULL REFERENCES policy_publication(id),
    tenant TEXT NOT NULL,
    agent TEXT NOT NULL,
    version TEXT NOT NULL,
    env TEXT NOT NULL,
    policy_hash TEXT NOT NULL REFERENCES policy_text(policy_hash),
    PRIMARY KEY (publication_id, tenant, agent, version, env)
);
"""
LOCK = 0x706F6C  # one publisher at a time, across replicas

Connection = psycopg.Connection[dict[str, Any]]


def connect(url: str) -> Connection:
    return psycopg.Connection[dict[str, Any]].connect(url, row_factory=dict_row, autocommit=True)


def init(conn: Connection) -> None:
    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK,))
        conn.execute(SCHEMA)


def latest(conn: Connection) -> dict[str, Any] | None:
    return conn.execute("SELECT * FROM policy_publication ORDER BY id DESC LIMIT 1").fetchone()


def record(
    conn: Connection,
    rules: Sequence[Rule],
    revision: str,
    bundle_sha256: str,
    cause: str,
    seconds: float | None,
) -> None:
    row = conn.execute(
        "INSERT INTO policy_publication (revision, bundle_sha256, cause, seconds_since_event)"
        " VALUES (%s, %s, %s, %s) RETURNING id",
        (revision, bundle_sha256, cause, seconds),
    ).fetchone()
    assert row
    for r in rules:
        conn.execute(
            "INSERT INTO policy_text VALUES (%s, %s) ON CONFLICT DO NOTHING",
            (r.policy_hash, r.rego),
        )
        conn.execute(
            "INSERT INTO policy_entry VALUES (%s, %s, %s, %s, %s, %s)",
            (row["id"], r.tenant, r.agent, r.version, r.env, r.policy_hash),
        )


def in_force(conn: Connection, at: datetime, tenant: str, agent: str) -> list[dict[str, Any]]:
    """The rules of one agent in the bundle that was in the store at ``at``."""
    return conn.execute(
        """SELECT p.published_at, p.revision, e.version, e.env, e.policy_hash, t.rego
             FROM policy_publication p
             JOIN policy_entry e ON e.publication_id = p.id
             JOIN policy_text t USING (policy_hash)
            WHERE p.id = (SELECT id FROM policy_publication WHERE published_at <= %s
                           ORDER BY published_at DESC, id DESC LIMIT 1)
              AND e.tenant = %s AND e.agent = %s
            ORDER BY e.version, e.env""",
        (at, tenant, agent),
    ).fetchall()
