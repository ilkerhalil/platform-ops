"""What a laptop or CI does not have, on one port: the in-house model (rule based), the
corporate identity provider (JWKS), Jira and GitHub (in memory) and a place for traces when
Elasticsearch is not started.

The model asks statement-helper if it can call other agents, calls the statement tool, then the
rules search if asked about a rule (`kural`) or the installment tool if asked to split a debt, or
reads
the Jira issue named in the question and comments on it if asked to (`yorum`). `[wait=N]` delays
the first answer by N seconds, `[hold=N]` the answer after a write. Every request is kept, so
that the e2e run can see what a box saw.
"""

import gzip
import json
import re
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

requests: list[dict[str, Any]] = []
traces: list[bytes] = []
comments: dict[str, list[dict[str, Any]]] = {}
pulls: list[dict[str, Any]] = []


def answer(body: dict[str, Any]) -> dict[str, Any]:
    messages = body["messages"]
    question = next((str(m["content"]) for m in messages if m["role"] == "user"), "")
    results = [str(m["content"]) for m in messages if m["role"] == "tool"]
    offered = {tool["function"]["name"] for tool in body.get("tools", [])}
    if not results and (wait := re.search(r"\[wait=(\d+)\]", question)):
        time.sleep(int(wait.group(1)))

    issue = re.search(r"[A-Z]{2,}-\d+", question)
    call: tuple[str, dict[str, Any]] | None = None
    if not results and "agent.peer_call" in offered:
        callee = "claim-triage" if "uzman" in question.lower() else "statement-helper"
        arguments = {"agent": callee, "input": "Ekstre borcu ve kural nedir?"}
        call = ("agent.peer_call", arguments)
    elif len(results) == 1 and "kb.search" in offered and "kural nedir" in question:
        call = ("kb.search", {"query": "kural"})
    elif not results and "card.get_statement" in offered:
        call = ("card.get_statement", {})
    elif len(results) == 1 and "card.create_installment" in offered and "taksit" in question:
        call = ("card.create_installment", {"amount": 3000, "installments": 3})
    elif not results and "jira.get_issue" in offered and issue:
        call = ("jira.get_issue", {"key": issue.group()})
    elif len(results) == 1 and "jira.add_comment" in offered and issue and "yorum" in question:
        call = ("jira.add_comment", {"key": issue.group(), "body": "Otomatik not."})
    elif not results and "github.create_draft_pr" in offered and "taslak" in question:
        arguments = {"owner": "platform", "repo": "sample", "head": "agent/e2e", "base": "main",
                     "title": "Sentetik taslak"}  # fmt: skip
        call = ("github.create_draft_pr", arguments)
    if call:
        function = {"name": call[0], "arguments": json.dumps(call[1])}
        tool_call = {"id": f"call-{len(results)}", "type": "function", "function": function}
        return {"role": "assistant", "content": None, "tool_calls": [tool_call]}

    if len(results) > 1 and (hold := re.search(r"\[hold=(\d+)\]", question)):
        time.sleep(int(hold.group(1)))
    debt = re.search(r'"period_debt":\s*([0-9.]+)', results[0]) if results else None
    text = f"Dönem borcunuz {debt.group(1)} TL." if debt else "tamam"
    if len(results) > 1 or (results and not debt):
        text += f" İşlem sonucu: {results[-1][:200]}"
    return {"role": "assistant", "content": text}


def jira(method: str, path: str, body: dict[str, Any]) -> tuple[int, object]:
    match = re.fullmatch(r"/jira/rest/api/2/issue/([^/]+)(/comment)?", path)
    if not match:
        return 404, None
    found = comments.setdefault(match.group(1), [])
    if method == "POST":
        made = {"id": str(len(found) + 1), "body": body["body"], "created": "2026-12-23T00:00:00"}
        found.append(made)
        return 201, made
    if match.group(2):
        return 200, {"comments": found[::-1], "total": len(found)}
    fields = {"summary": "Sentetik kayit", "status": {"name": "Open"},
              "issuetype": {"name": "Task"}, "description": "Dis kaynakli metin."}  # fmt: skip
    return 200, {"key": match.group(1), "fields": fields}


def github(method: str, path: str, body: dict[str, Any]) -> tuple[int, object]:
    match = re.fullmatch(r"/github/repos/([^/]+/[^/]+)/pulls(?:/(\d+))?", path)
    if not match:
        return 404, None
    repo, number = match.groups()
    if method == "POST":
        made = body | {"number": len(pulls) + 1, "state": "open", "head": {"ref": body["head"]},
                       "base": {"ref": body["base"]}}  # fmt: skip
        made["html_url"] = f"https://github.invalid/{repo}/pull/{made['number']}"
        pulls.append(made)
        return 201, made
    if number:
        return 200, pulls[int(number) - 1]
    return 200, pulls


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
        elif self.path == "/stub/jira-comments":
            self.reply(200, comments)
        elif self.path == "/stub/pulls":
            self.reply(200, pulls)
        elif self.path.startswith("/github/"):
            self.reply(*github("GET", urlsplit(self.path).path, {}))
        elif self.path.startswith("/jira/"):
            self.reply(*jira("GET", urlsplit(self.path).path, {}))
        elif self.path == "/stub/traces":
            self.reply(200, raw=b"\n".join(traces))
        else:
            self.reply(404)

    def do_POST(self) -> None:
        raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        if self.headers.get("Content-Encoding") == "gzip":
            raw = gzip.decompress(raw)
        if self.path.startswith("/jira/"):
            self.reply(*jira("POST", self.path, json.loads(raw)))
        elif self.path.startswith("/github/"):
            self.reply(*github("POST", self.path, json.loads(raw)))
        elif self.path.startswith("/_bulk"):  # the Collector's Elasticsearch exporter
            items = [{"create": {"status": 201}}] * (len(raw.splitlines()) // 2)
            traces.extend(raw.splitlines()[1::2])
            self.reply(200, {"errors": False, "items": items})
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
