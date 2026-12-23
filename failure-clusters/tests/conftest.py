"""SYNTHETIC failures and one fake server for platform-api, trace-reader, the content store and
the model endpoint. The fake model is deterministic: it reads the fault word of a digest and
embeds a sentence near the axis of that word. No real run, no real model."""

import hashlib
import json
import threading
from collections.abc import Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest

FAULTS = ["timeout", "denied", "wrongamount", "emptyresult"]
ONE_OFFS = ["meteor", "eclipse"]
AXES = FAULTS + ONE_OFFS


def run_id(number: int) -> str:
    return f"run_{number:032x}"


@dataclass
class World:
    runs: dict[str, dict[str, Any]] = field(default_factory=dict)  # GET /v1/runs, failed
    feedback: list[dict[str, Any]] = field(default_factory=list)
    digests: dict[str, str] = field(default_factory=dict)
    fault: dict[str, str] = field(default_factory=dict)  # the hand label of each run
    requests: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    url: str = ""

    def add(self, number: int, fault: str, version: str = "1.1.0", *, rated: bool = False) -> str:
        run = run_id(number)
        row = {
            "run_id": run,
            "agent": "claim-triage",
            "version": version,
            "created_at": f"2026-12-{1 + number % 28:02d}T10:00:00+00:00",
        }
        if rated:
            row |= {"label": "wrong", "source": "user", "reason": None, "error_type": None}
            self.feedback.append(row)
        else:
            self.runs[run] = row
        self.digests[run] = f"SYNTHETIC digest. run {number} fault={fault}"
        self.fault[run] = fault
        return run

    def week(self, start: int = 1, faults: list[str] = FAULTS, size: int = 12) -> None:
        number = start
        for fault in faults:
            for index in range(size):
                self.add(number, fault, rated=index % 4 == 0)
                number += 1


def _embedding(sentence: str) -> list[float]:
    fault = sentence.split()[-1]
    noise = hashlib.sha256(sentence.encode()).digest()
    return [float(axis == fault) + noise[i] / 2550 for i, axis in enumerate(AXES)]


def _handler(world: World) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args: object) -> None:
            pass

        def _send(self, body: Any, status: int = 200) -> None:
            data = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:
            url = urlsplit(self.path)
            query = {k: v[0] for k, v in parse_qs(url.query).items()}
            world.requests.append((url.path, query))
            parts = url.path.strip("/").split("/")
            if url.path == "/v1/runs":
                rows = sorted(world.runs.values(), key=lambda r: r["run_id"], reverse=True)
                rows = [r for r in rows if r["run_id"] < query.get("before", "run_z")]
                self._send(rows[: int(query["limit"])])
            elif url.path == "/v1/feedback":
                self._send(world.feedback)
            elif parts[-1] == "digest":
                text = world.digests.get(parts[2])
                self._send({"run_id": parts[2], "text": text}, 200 if text else 404)
            elif parts[-1] == "steps":  # the content store, for `catalog failure draft`
                step = {"step_id": "s1", "kind": "model", "name": "m", "created_at": "1"}
                self._send({"steps": [step | {"parts": ["input"]}]})
            else:
                self._send({"items": [{"role": "user", "content": "SYNTHETIC question"}]})

        def do_POST(self) -> None:
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            world.requests.append((self.path, body))
            if self.path.endswith("/embeddings"):
                rows = [{"index": i, "embedding": _embedding(t)}
                        for i, t in enumerate(body["input"])]  # fmt: skip
                self._send({"data": rows[::-1]})
                return
            digest = json.loads(body["messages"][1]["content"])["digest"]
            fault = digest.rsplit("fault=", 1)[-1]
            content = json.dumps({"cause": f"SYNTHETIC failure of kind {fault}"})
            if fault == "garbled":
                content = "no idea"
            self._send({"choices": [{"message": {"content": content}}]})

    return Handler


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> Iterator[World]:
    made = World()
    server = ThreadingHTTPServer(("127.0.0.1", 0), _handler(made))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    made.url = f"http://127.0.0.1:{server.server_port}"
    for name in ("PLATFORM_API_URL", "TRACE_READER_URL", "LLM_BASE_URL", "CONTENT_URL"):
        monkeypatch.setenv(name, made.url)
    for name in ("PLATFORM_API_TOKEN", "CONTENT_TOKEN", "LLM_KEY"):
        monkeypatch.setenv(name, "test")
    monkeypatch.setenv("SUMMARY_MODEL", "fake-small")
    monkeypatch.setenv("EMBEDDING_MODEL", "fake-embed")
    yield made
    server.shutdown()
