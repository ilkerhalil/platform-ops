from __future__ import annotations

import json
import threading
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import psycopg
import pytest
from cryptography.exceptions import InvalidTag

from content_store.blobs import Blobs, encode
from content_store.config import Settings
from content_store.index import Index
from content_store.retention import Rules, RunFacts, decide, purge, sampled

RULES = Rules(sample_ratio=0.0, max_days=90)


class PlatformApi:
    """platform-api's two read endpoints."""

    def __init__(self) -> None:
        self.status: dict[str, str] = {}
        self.wrong: list[str] = []
        api = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                path = urlsplit(self.path).path
                body: Any = None
                if path == "/v1/feedback":
                    body = [{"run_id": r} for r in api.wrong]
                elif (run := path.removeprefix("/v1/runs/")) in api.status:
                    body = {"run_id": run, "status": api.status[run]}
                authorized = self.headers["Authorization"] == "Bearer service-acme"
                self.send_response(200 if body is not None and authorized else 404)
                self.end_headers()
                self.wfile.write(json.dumps(body).encode())

            def log_message(self, format: str, *args: object) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"


@pytest.fixture
def api() -> Iterator[PlatformApi]:
    value = PlatformApi()
    yield value
    value.server.shutdown()


@pytest.fixture
def store(settings: Settings) -> Iterator[tuple[Index, Blobs]]:
    index = Index(settings.database_url)
    index.init()
    blobs = Blobs(
        settings.s3_endpoint,
        settings.s3_bucket,
        settings.s3_access_key,
        settings.s3_secret_key,
        settings.keys_dir,
        settings.active_key,
    )
    blobs.ensure_bucket()
    yield index, blobs
    index.close()


def write(store: tuple[Index, Blobs], version: str, *items: str, run: str = "") -> str:
    index, blobs = store
    run = run or f"run_{uuid.uuid4().hex}"
    index.write(
        blobs,
        claims={"tenant": "acme", "run_id": run, "agent": "a", "version": version},
        step_id="call",
        part="input",
        name="m",
        items=[encode(item) for item in items],
    )
    return run


def age(settings: Settings, days: int, run: str | None = None) -> None:
    with psycopg.connect(settings.database_url, autocommit=True) as conn:
        conn.execute(
            "UPDATE content_run SET first_at = now() - %s WHERE %s::text IS NULL OR run_id = %s",
            (timedelta(days=days), run, run),
        )


def runs(settings: Settings) -> set[str]:
    with psycopg.connect(settings.database_url) as conn:
        return {r[0] for r in conn.execute("SELECT run_id FROM content_run")}


def test_keeps_failed_badly_rated_and_new_versions(
    store: tuple[Index, Blobs], settings: Settings, api: PlatformApi, tmp_path: Path
) -> None:
    index, blobs = store
    (tmp_path / "acme").write_text("service-acme\n")
    facts = RunFacts(api.url, tmp_path)
    failed = write(store, "1.0.0", "shared", "of the failed run")
    rated = write(store, "1.0.0", "shared")
    good = write(store, "1.0.0", "shared", "only the good run")
    unknown = write(store, "1.0.0", "unreadable")
    fresh_version = write(store, "2.0.0", "of the new version")
    recent = write(store, "1.0.0", "recent")
    age(settings, 30)
    age(settings, 1, recent)
    # Version 1.0.0 has been around for long, 2.0.0 is new.
    with psycopg.connect(settings.database_url, autocommit=True) as conn:
        conn.execute(
            "UPDATE content_version SET first_at = now() - interval '60 days'"
            " WHERE version = '1.0.0'"
        )
        conn.execute(
            "UPDATE content_version SET first_at = now() - interval '35 days'"
            " WHERE version = '2.0.0'"
        )
    api.status = {failed: "failed", rated: "completed", good: "completed"}
    api.wrong = [rated]

    decide(index, facts, RULES, datetime.now(UTC))
    assert purge(index, blobs, RULES, datetime.now(UTC)) == (1, 1)
    assert runs(settings) == {failed, rated, unknown, fresh_version, recent}
    assert blobs.get("acme", encode("shared")[0]) == b'"shared"'
    with pytest.raises(blobs._s3.exceptions.NoSuchKey):
        blobs.get("acme", encode("only the good run")[0])

    # Past the absolute limit nothing stays.
    age(settings, 100)
    assert purge(index, blobs, RULES, datetime.now(UTC))[0] == 5
    assert blobs._s3.list_objects_v2(Bucket=settings.s3_bucket)["KeyCount"] == 0


def stored(store: tuple[Index, Blobs]) -> int:
    return sum(len(page) for page in store[1].pages())


def test_an_upload_whose_transaction_failed_is_removed(
    store: tuple[Index, Blobs], monkeypatch: pytest.MonkeyPatch
) -> None:
    index, blobs = store
    put = blobs.put

    def put_then_fail(tenant: str, digest: str, data: bytes) -> None:
        put(tenant, digest, data)
        raise ConnectionError("lost after the upload")

    kept = write(store, "1.0.0", "has a row")
    monkeypatch.setattr(blobs, "put", put_then_fail)
    with pytest.raises(ConnectionError):
        write(store, "1.0.0", "never got a row")
    monkeypatch.undo()
    assert stored(store) == 2

    assert purge(index, blobs, RULES, datetime.now(UTC)) == (0, 1)
    assert stored(store) == 1 and kept
    assert blobs.get("acme", encode("has a row")[0]) == b'"has a row"'


def test_a_deletion_that_failed_is_done_by_the_next_purge(
    store: tuple[Index, Blobs], settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    index, blobs = store
    write(store, "1.0.0", "too old")
    age(settings, 100)

    def refuse(tenant: str, digest: str) -> None:
        raise ConnectionError("the store is away")

    monkeypatch.setattr(blobs, "delete", refuse)
    with pytest.raises(ConnectionError):
        purge(index, blobs, RULES, datetime.now(UTC))
    monkeypatch.undo()
    assert runs(settings) == set() and stored(store) == 1

    assert purge(index, blobs, RULES, datetime.now(UTC)) == (0, 1)
    assert stored(store) == 0


def test_orphans_beyond_one_listing_page_are_removed(store: tuple[Index, Blobs]) -> None:
    index, blobs = store
    for number in range(1001):
        blobs.put("acme", *encode(f"orphan {number}"))
    assert purge(index, blobs, RULES, datetime.now(UTC)) == (0, 1001)
    assert stored(store) == 0


def test_the_sample_ratio_is_applied_to_the_rest() -> None:
    ids = [f"run_{i:032x}" for i in range(2000)]
    assert 400 < sum(sampled(i, 0.25) for i in ids) < 600
    assert not any(sampled(i, 0.0) for i in ids) and all(sampled(i, 1.0) for i in ids)


def test_writing_while_purging_never_loses_an_object(
    store: tuple[Index, Blobs], settings: Settings
) -> None:
    index, blobs = store
    done = threading.Event()

    def churn() -> None:
        while not done.is_set():
            purge(index, blobs, Rules(sample_ratio=0, max_days=10), datetime.now(UTC))

    collector = threading.Thread(target=churn)
    collector.start()
    try:
        for _ in range(30):
            old = write(store, "1.0.0", "contested")
            age(settings, 20, old)
            kept = write(store, "1.0.0", "contested")
            assert blobs.get("acme", encode("contested")[0]) == b'"contested"'
            age(settings, 20, kept)
    finally:
        done.set()
        collector.join()


def test_a_changed_object_is_not_returned(store: tuple[Index, Blobs], settings: Settings) -> None:
    index, blobs = store
    write(store, "1.0.0", "a", "b")
    first, second = encode("a")[0], encode("b")[0]
    other = blobs._s3.get_object(
        Bucket=settings.s3_bucket, Key=f"acme/{second.removeprefix('sha256:')}"
    )["Body"].read()
    blobs._s3.put_object(
        Bucket=settings.s3_bucket, Key=f"acme/{first.removeprefix('sha256:')}", Body=other
    )
    with pytest.raises(InvalidTag):
        blobs.get("acme", first)
