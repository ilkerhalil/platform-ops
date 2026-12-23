"""Stand-in for Elasticsearch and for an OTLP/HTTP receiver, run in a container: prints every
request as one JSON line."""

import base64
import gzip
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class Handler(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        body = self.rfile.read(int(self.headers["Content-Length"]))
        if self.headers.get("Content-Encoding") == "gzip":
            body = gzip.decompress(body)
        record = {
            "path": self.path,
            "headers": {key.lower(): value for key, value in self.headers.items()},
            "body": base64.b64encode(body).decode(),
        }
        print(json.dumps(record), flush=True)
        reply = b""
        if "_bulk" in self.path:  # one result per document: an action line and a source line
            items = [{"create": {"status": 201}}] * (len(body.splitlines()) // 2)
            reply = json.dumps({"errors": False, "items": items}).encode()
        self.send_response(200)
        self.send_header("X-Elastic-Product", "Elasticsearch")
        self.send_header("Content-Type", "application/json" if reply else "application/x-protobuf")
        self.send_header("Content-Length", str(len(reply)))
        self.end_headers()
        self.wfile.write(reply)

    def log_message(self, format: str, *args: object) -> None:
        pass


ThreadingHTTPServer(("0.0.0.0", 4318), Handler).serve_forever()
