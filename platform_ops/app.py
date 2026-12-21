"""platform-ops stage 1: run records, span collection, timeline and cost.

Deliberately small: metadata only (no message bodies), SQLite storage, one
FastAPI process.  Content store / encryption / live eval are later stages per
the architecture note.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import sqlite3
import time
import uuid
from typing import Any

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

app = FastAPI(title="platform-ops", version="0.1.0")


def _db_path() -> str:
    return os.environ.get("PLATFORM_OPS_DB", str(os.path.join(os.getcwd(), "platform-ops.db")))


def _connect() -> sqlite3.Connection:
    con = sqlite3.connect(_db_path(), timeout=10)
    con.row_factory = sqlite3.Row
    con.executescript(
        """
        CREATE TABLE IF NOT EXISTS run (
            trace_id TEXT PRIMARY KEY,
            parent_trace_id TEXT,
            request_id TEXT,
            agent TEXT NOT NULL,
            version TEXT NOT NULL,
            package_digest TEXT NOT NULL,
            environment TEXT NOT NULL,
            on_behalf_json TEXT NOT NULL,
            chain_json TEXT NOT NULL,
            tainted INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL,
            created_at REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS span (
            trace_id TEXT NOT NULL,
            span_id TEXT NOT NULL,
            parent_span_id TEXT,
            name TEXT NOT NULL,
            kind TEXT NOT NULL,
            start_ns INTEGER NOT NULL,
            end_ns INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'ok',
            attributes_json TEXT NOT NULL DEFAULT '{}',
            PRIMARY KEY (trace_id, span_id)
        );
        CREATE TABLE IF NOT EXISTS content (
            content_id TEXT PRIMARY KEY,
            trace_id TEXT NOT NULL,
            role TEXT NOT NULL,
            ciphertext BLOB NOT NULL,
            nonce BLOB NOT NULL,
            sha256 TEXT NOT NULL,
            created_at REAL NOT NULL
        );
        """
    )
    return con


def _content_key() -> bytes:
    raw = os.environ.get("PLATFORM_CONTENT_KEY", "")
    if not raw:
        raise HTTPException(status_code=503, detail={"error": "content_store_not_configured"})
    try:
        key = base64.b64decode(raw)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=503, detail={"error": "content_key_invalid"}) from exc
    if len(key) != 32:
        raise HTTPException(status_code=503, detail={"error": "content_key_must_be_32_bytes_base64"})
    return key


class ContentIn(BaseModel):
    trace_id: str = Field(min_length=1)
    role: str = Field(min_length=1)
    content: str


class RunIn(BaseModel):
    trace_id: str
    parent_trace_id: str | None = None
    request_id: str | None = None
    agent: str
    version: str
    package_digest: str
    environment: str
    on_behalf: dict[str, Any] = Field(default_factory=dict)
    chain: list[str] = Field(default_factory=list)
    tainted: bool = False
    status: str = "calisiyor"


class SpanIn(BaseModel):
    span_id: str
    parent_span_id: str | None = None
    name: str
    kind: str = "control"
    start_ns: int
    end_ns: int
    status: str = "ok"
    attributes: dict[str, Any] = Field(default_factory=dict)


class SpansIn(BaseModel):
    trace_id: str
    spans: list[SpanIn]


def _upsert_run(con: sqlite3.Connection, run: RunIn) -> None:
    existing = con.execute("SELECT created_at FROM run WHERE trace_id=?", (run.trace_id,)).fetchone()
    if existing is None:
        con.execute(
            "INSERT INTO run VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                run.trace_id,
                run.parent_trace_id,
                run.request_id,
                run.agent,
                run.version,
                run.package_digest,
                run.environment,
                json.dumps(run.on_behalf, ensure_ascii=False),
                json.dumps(run.chain, ensure_ascii=False),
                int(run.tainted),
                run.status,
                time.time(),
            ),
        )
    else:
        con.execute(
            "UPDATE run SET status=?, tainted=? WHERE trace_id=?",
            (run.status, int(run.tainted), run.trace_id),
        )


def _run_dict(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "trace_id": row["trace_id"],
        "parent_trace_id": row["parent_trace_id"],
        "request_id": row["request_id"],
        "agent": row["agent"],
        "version": row["version"],
        "package_digest": row["package_digest"],
        "environment": row["environment"],
        "on_behalf": json.loads(row["on_behalf_json"]),
        "chain": json.loads(row["chain_json"]),
        "tainted": bool(row["tainted"]),
        "status": row["status"],
        "created_at": row["created_at"],
    }


def _span_dict(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "trace_id": row["trace_id"],
        "span_id": row["span_id"],
        "parent_span_id": row["parent_span_id"],
        "name": row["name"],
        "kind": row["kind"],
        "start_ns": row["start_ns"],
        "end_ns": row["end_ns"],
        "duration_ms": round((row["end_ns"] - row["start_ns"]) / 1_000_000, 3),
        "status": row["status"],
        "attributes": json.loads(row["attributes_json"]),
    }


def _usage(spans: list[dict[str, Any]]) -> tuple[int, int]:
    prompt = completion = 0
    for s in spans:
        attrs = s["attributes"]
        if s["kind"] == "model":
            prompt += int(attrs.get("prompt_tokens", 0) or 0)
            completion += int(attrs.get("completion_tokens", 0) or 0)
    return prompt, completion


def _cost(prompt_tokens: int, completion_tokens: int) -> float:
    pin = float(os.environ.get("MODEL_INPUT_USD_PER_1K", "0.001"))
    pout = float(os.environ.get("MODEL_OUTPUT_USD_PER_1K", "0.002"))
    return round(prompt_tokens / 1000 * pin + completion_tokens / 1000 * pout, 6)


def _summary(con: sqlite3.Connection, run_row: sqlite3.Row) -> dict[str, Any]:
    spans = [
        _span_dict(r)
        for r in con.execute(
            "SELECT * FROM span WHERE trace_id=? ORDER BY start_ns, span_id", (run_row["trace_id"],)
        ).fetchall()
    ]
    prompt, completion = _usage(spans)
    started = min((s["start_ns"] for s in spans), default=None)
    ended = max((s["end_ns"] for s in spans), default=None)
    return {
        "run": _run_dict(run_row),
        "spans": spans,
        "duration_ms": round((ended - started) / 1_000_000, 3) if started and ended else 0.0,
        "tokens": {"prompt": prompt, "completion": completion, "total": prompt + completion},
        "cost_usd": _cost(prompt, completion),
    }


@app.get("/healthz")
def healthz() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/v1/runs", status_code=201)
def register_run(body: RunIn) -> dict[str, Any]:
    con = _connect()
    try:
        _upsert_run(con, body)
        con.commit()
        return _run_dict(con.execute("SELECT * FROM run WHERE trace_id=?", (body.trace_id,)).fetchone())
    finally:
        con.close()


@app.get("/v1/runs")
def list_runs(limit: int = 50) -> dict[str, Any]:
    limit = max(1, min(limit, 200))
    con = _connect()
    try:
        rows = con.execute("SELECT * FROM run ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
        return {"runs": [_run_dict(r) for r in rows], "total": len(rows)}
    finally:
        con.close()


@app.get("/v1/runs/{trace_id}")
def get_run(trace_id: str) -> dict[str, Any]:
    con = _connect()
    try:
        row = con.execute("SELECT * FROM run WHERE trace_id=?", (trace_id,)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail={"error": "run_not_found", "trace_id": trace_id})
        return _summary(con, row)
    finally:
        con.close()


@app.post("/v1/runs/{trace_id}:status")
def update_status(trace_id: str, body: dict[str, Any]) -> dict[str, Any]:
    con = _connect()
    try:
        row = con.execute("SELECT * FROM run WHERE trace_id=?", (trace_id,)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail={"error": "run_not_found", "trace_id": trace_id})
        status = str(body.get("status", ""))
        if not status:
            raise HTTPException(status_code=422, detail={"error": "status_required"})
        con.execute(
            "UPDATE run SET status=?, tainted=? WHERE trace_id=?",
            (status, int(bool(body.get("tainted", bool(row["tainted"])))), trace_id),
        )
        con.commit()
        return _run_dict(con.execute("SELECT * FROM run WHERE trace_id=?", (trace_id,)).fetchone())
    finally:
        con.close()


@app.post("/v1/traces/spans", status_code=202)
def add_spans(body: SpansIn) -> dict[str, Any]:
    con = _connect()
    try:
        existing = con.execute("SELECT 1 FROM run WHERE trace_id=?", (body.trace_id,)).fetchone()
        for s in body.spans:
            con.execute(
                """INSERT INTO span VALUES (?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(trace_id, span_id) DO UPDATE SET
                     parent_span_id=excluded.parent_span_id, name=excluded.name, kind=excluded.kind,
                     start_ns=excluded.start_ns, end_ns=excluded.end_ns, status=excluded.status,
                     attributes_json=excluded.attributes_json""",
                (
                    body.trace_id,
                    s.span_id,
                    s.parent_span_id,
                    s.name,
                    s.kind,
                    s.start_ns,
                    s.end_ns,
                    s.status,
                    json.dumps(s.attributes, ensure_ascii=False),
                ),
            )
        con.commit()
        return {"accepted": len(body.spans), "run_registered": existing is not None}
    finally:
        con.close()


@app.post("/v1/content", status_code=201)
def store_content(body: ContentIn) -> dict[str, Any]:
    """Encrypted message store: plaintext never lands in SQLite (AES-256-GCM, AAD=trace_id)."""
    key = _content_key()
    nonce = secrets.token_bytes(12)
    ciphertext = AESGCM(key).encrypt(nonce, body.content.encode("utf-8"), body.trace_id.encode("utf-8"))
    digest = "sha256:" + hashlib.sha256(body.content.encode("utf-8")).hexdigest()
    content_id = "cnt_" + uuid.uuid4().hex[:16]
    con = _connect()
    try:
        con.execute(
            "INSERT INTO content (content_id,trace_id,role,ciphertext,nonce,sha256,created_at) VALUES (?,?,?,?,?,?,?)",
            (content_id, body.trace_id, body.role, ciphertext, nonce, digest, time.time()),
        )
        con.commit()
    finally:
        con.close()
    return {"content_id": content_id, "trace_id": body.trace_id, "role": body.role, "sha256": digest}


@app.get("/v1/content/{content_id}")
def read_content(content_id: str) -> dict[str, Any]:
    key = _content_key()
    con = _connect()
    try:
        row = con.execute("SELECT * FROM content WHERE content_id=?", (content_id,)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail={"error": "content_not_found"})
        try:
            text = AESGCM(key).decrypt(bytes(row["nonce"]), bytes(row["ciphertext"]), row["trace_id"].encode("utf-8")).decode("utf-8")
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=422, detail={"error": "content_decrypt_failed"}) from exc
        return {"content_id": content_id, "trace_id": row["trace_id"], "role": row["role"], "content": text, "sha256": row["sha256"]}
    finally:
        con.close()


@app.get("/v1/cost")
def cost_by_agent(agent: str | None = None) -> dict[str, Any]:
    con = _connect()
    try:
        query = (
            "SELECT r.agent AS agent, s.* FROM run r JOIN span s ON s.trace_id=r.trace_id WHERE r.agent=?"
            if agent
            else "SELECT '' AS agent, s.* FROM span s"
        )
        params: tuple[Any, ...] = (agent,) if agent else ()
        rows = con.execute(query, params).fetchall()
        per: dict[str, dict[str, float]] = {}
        for row in rows:
            span = _span_dict(row)
            if span["kind"] != "model":
                continue
            key = row["agent"] if agent else ""
            bucket = per.setdefault(key, {"prompt_tokens": 0, "completion_tokens": 0, "cost_usd": 0.0})
            p = int(span["attributes"].get("prompt_tokens", 0) or 0)
            c = int(span["attributes"].get("completion_tokens", 0) or 0)
            bucket["prompt_tokens"] += p
            bucket["completion_tokens"] += c
            bucket["cost_usd"] = round(bucket["cost_usd"] + _cost(p, c), 6)
        return {"agents": per}
    finally:
        con.close()
