"""The three things a laptop or CI does not have, on one port: the in-house model (rule based),
the corporate identity provider (JWKS) and a place for traces when Langfuse is not started.

The model calls the statement tool, then the installment tool if asked to split a debt, then
answers with the debt the tool returned. `[wait=N]` in the question delays the first answer by
N seconds. Every request is kept, so that the e2e run can see what a box saw.
"""

import gzip
import json
import re
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

requests: list[dict[str, Any]] = []
traces: list[bytes] = []


def answer(body: dict[str, Any]) -> dict[str, Any]:
    messages = body["messages"]
    question = next((str(m["content"]) for m in messages if m["role"] == "user"), "")
    results = [str(m["content"]) for m in messages if m["role"] == "tool"]
    offered = {tool["function"]["name"] for tool in body.get("tools", [])}
    if not results and (wait := re.search(r"\[wait=(\d+)\]", question)):
        time.sleep(int(wait.group(1)))

    call: tuple[str, dict[str, Any]] | None = None
    if not results and "card.get_statement" in offered:
        call = ("card.get_statement", {})
    elif len(results) == 1 and "card.create_installment" in offered and "taksit" in question:
        call = ("card.create_installment", {"amount": 3000, "installments": 3})
    if call:
        function = {"name": call[0], "arguments": json.dumps(call[1])}
        tool_call = {"id": f"call-{len(results)}", "type": "function", "function": function}
        return {"role": "assistant", "content": None, "tool_calls": [tool_call]}

    debt = re.search(r'"period_debt":\s*([0-9.]+)', results[0]) if results else None
    text = f"Dönem borcunuz {debt.group(1)} TL." if debt else "bilmiyorum"
    return {"role": "assistant", "content": text}


class Handler(BaseHTTPRequestHandler):
    def reply(self, status: int, body: object = None, raw: bytes | None = None) -> None:
        data = raw if raw is not None else b"" if body is None else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        if self.path == "/jwks.json":
            self.reply(200, raw=Path("/state/oidc/jwks.json").read_bytes())
        elif self.path == "/stub/model-requests":
            self.reply(200, requests)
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
        elif self.path.endswith("/chat/completions"):
            body = json.loads(raw)
            requests.append(body)
            message = answer(body)
            self.reply(200, {
                "id": "fake", "object": "chat.completion", "created": int(time.time()),
                "model": body["model"],
                "choices": [{"index": 0, "message": message,
                             "finish_reason": "tool_calls" if "tool_calls" in message else "stop"}],
                "usage": {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18},
            })  # fmt: skip
        else:
            self.reply(404)

    def log_message(self, format: str, *args: object) -> None:
        pass


ThreadingHTTPServer(("0.0.0.0", 8000), Handler).serve_forever()
