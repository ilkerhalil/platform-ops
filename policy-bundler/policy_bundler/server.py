"""Runs the job: on docket's publish webhook, and on a timer as a safety net."""

from __future__ import annotations

import json
import logging
import threading
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from docket.signing import SignatureError, verify

from .config import Settings
from .job import Publisher

log = logging.getLogger("policy_bundler")
# The docket actions that can change what the bundle says. The webhook subscribes to these only:
# `policy.export` is written by the bundler itself and must not trigger it.
EVENTS = (
    "agent.retire",
    "catalog.server.revoke",
    "catalog.server.upsert",
    "catalog.tool.approval_revoked",
    "catalog.tool.upsert",
    "deployment.drain",
    "policy.upsert",
    "version.promote",
    "version.promote_approved",
    "version.promote_canary",
    "version.rollback",
)


class Service:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.publisher = Publisher(settings)
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._pending: datetime | None = None
        self._lock = threading.Lock()
        self._worker = threading.Thread(target=self._loop, daemon=True)
        self.http = ThreadingHTTPServer(("0.0.0.0", settings.port), _handler(self))

    def notify(self, event_at: datetime) -> None:
        with self._lock:
            # Several events before one round: measure from the oldest.
            self._pending = min(self._pending or event_at, event_at)
        self._wake.set()

    def _loop(self) -> None:
        self.publisher.run("start")
        while not self._stop.is_set():
            self._wake.wait(self.settings.interval_seconds)
            if self._stop.is_set():
                return
            self._wake.clear()
            with self._lock:
                event_at, self._pending = self._pending, None
            self.publisher.run("webhook" if event_at else "timer", event_at)

    def start(self) -> None:
        threading.Thread(target=self.http.serve_forever, daemon=True).start()
        self._worker.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        self.http.shutdown()
        self.http.server_close()
        self._worker.join(timeout=150)
        self.publisher.close()


def _handler(service: Service) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def _reply(self, status: int, body: str = "") -> None:
            data = body.encode()
            self.send_response(status)
            self.send_header("Content-Type", "text/plain; version=0.0.4")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:
            publisher = service.publisher
            if self.path == "/healthz":
                self._reply(200, "ok")
            elif self.path == "/metrics":
                self._reply(
                    200,
                    f"policy_bundle_build_ok {int(publisher.ok)}\n"
                    f"policy_bundle_last_success_timestamp_seconds {publisher.last_success}\n",
                )
            else:
                self._reply(404)

        def do_POST(self) -> None:
            if self.path != "/webhook":
                return self._reply(404)
            length = int(self.headers.get("Content-Length") or 0)
            if not 0 < length <= 1_000_000:
                return self._reply(400)
            body = self.rfile.read(length)
            try:
                verify(
                    body.decode(),
                    self.headers.get("X-Registry-Signature", ""),
                    service.settings.webhook_secret,
                )
                event_at = datetime.fromisoformat(json.loads(body)["ts"])
            except (SignatureError, ValueError, KeyError, TypeError):
                return self._reply(401)
            service.notify(event_at)
            self._reply(202)

        def log_message(self, format: str, *args: object) -> None:
            log.debug(format, *args)

    return Handler
