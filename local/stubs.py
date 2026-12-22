"""Stand-ins for what a laptop or CI does not have, on one port:

the in-house model (fixed answer), the corporate identity provider (JWKS), the runtime-controller
(it needs Kubernetes) and a place for traces when Langfuse is not started.
"""

import gzip
import json
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

boxes: dict[str, dict[str, Any]] = {}
traces: list[bytes] = []
ANSWER = "fixed answer of the fake model"


class Handler(BaseHTTPRequestHandler):
    def reply(self, status: int, body: object = None, raw: bytes | None = None) -> None:
        data = raw if raw is not None else b"" if body is None else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def box(self, run_id: str) -> dict[str, Any]:
        return {"run_id": run_id, "phase": "running"}

    def do_GET(self) -> None:
        name = self.path.rsplit("/", 1)[-1]
        if self.path == "/jwks.json":
            self.reply(200, raw=Path("/state/oidc/jwks.json").read_bytes())
        elif self.path.startswith("/v1/boxes/") and name in boxes:
            self.reply(200, self.box(name))
        elif self.path.startswith("/stub/boxes/") and name in boxes:
            self.reply(200, boxes[name])
        elif self.path == "/stub/traces":
            self.reply(200, raw=b"".join(traces))
        else:
            self.reply(404)

    def do_POST(self) -> None:
        raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        if self.headers.get("Content-Encoding") == "gzip":
            raw = gzip.decompress(raw)
        if self.path == "/v1/traces":
            traces.append(raw)
            self.reply(200)
            return
        body = json.loads(raw)
        if self.path == "/v1/boxes":
            boxes[body["run_id"]] = body
            self.reply(201, self.box(body["run_id"]))
        elif self.path.endswith("/chat/completions"):
            self.reply(200, {
                "id": "fake", "object": "chat.completion", "created": int(time.time()),
                "model": body["model"],
                "choices": [{"index": 0, "finish_reason": "stop",
                             "message": {"role": "assistant", "content": ANSWER}}],
                "usage": {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18},
            })  # fmt: skip
        else:
            self.reply(404)

    def do_DELETE(self) -> None:
        self.reply(204)

    def log_message(self, format: str, *args: object) -> None:
        pass


ThreadingHTTPServer(("0.0.0.0", 8000), Handler).serve_forever()
