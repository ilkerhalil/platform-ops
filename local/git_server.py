"""The local stand-in for the team's Git server: git-http-backend with one repository,
platform/sample, and agent-runtime's pre-receive hook. It knows one user, the gateway's
`agent-box`.
"""

import base64
import os
import shutil
import subprocess
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path("/tmp/repos")


def git(*args: str, cwd: Path | None = None) -> None:
    who = {f"GIT_{role}_{key}": value for role in ("AUTHOR", "COMMITTER")
           for key, value in (("NAME", "local"), ("EMAIL", "local@example.invalid"))}  # fmt: skip
    subprocess.run(["git", *args], cwd=cwd, env=os.environ | who, check=True, capture_output=True)


def seed() -> None:
    bare, work = ROOT / "platform" / "sample.git", ROOT / "seed"
    if bare.exists():
        return
    git("init", "--bare", "--initial-branch=main", str(bare))
    git("config", "http.receivepack", "true", cwd=bare)
    git("init", "--initial-branch=main", str(work))
    (work / "README").write_text("synthetic\n")
    git("add", ".", cwd=work)
    git("commit", "-m", "seed", cwd=work)
    git("push", str(bare), "main", cwd=work)
    shutil.copy("/pre-receive", bare / "hooks" / "pre-receive")
    (bare / "hooks" / "pre-receive").chmod(0o755)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def body(self) -> bytes:
        if self.headers.get("Transfer-Encoding", "").lower() != "chunked":
            return self.rfile.read(int(self.headers.get("Content-Length") or 0))
        data = b""
        while size := int(self.rfile.readline().split(b";")[0], 16):
            data += self.rfile.read(size)
            self.rfile.readline()
        self.rfile.readline()
        return data

    def serve(self) -> None:
        body = self.body()
        expected = base64.b64encode(f"agent-box:{os.environ['GIT_TOKEN']}".encode()).decode()
        if self.headers.get("Authorization") != f"Basic {expected}":
            return self.reply(401, {}, b"")
        url = urlsplit(self.path)
        env = {
            "PATH": os.environ["PATH"],
            "HOME": "/tmp",
            "GIT_PROJECT_ROOT": str(ROOT),
            "GIT_HTTP_EXPORT_ALL": "1",
            "PATH_INFO": url.path,
            "QUERY_STRING": url.query,
            "REQUEST_METHOD": self.command,
            "REMOTE_USER": "agent-box",
            "CONTENT_TYPE": self.headers.get("Content-Type", ""),
            "CONTENT_LENGTH": str(len(body)),
        } | {"HTTP_" + k.upper().replace("-", "_"): v for k, v in self.headers.items()}
        if protocol := self.headers.get("Git-Protocol"):
            env["GIT_PROTOCOL"] = protocol
        done = subprocess.run(["git", "http-backend"], input=body, env=env, capture_output=True)
        head, _, content = done.stdout.partition(b"\r\n\r\n")
        fields = dict(line.split(": ", 1) for line in head.decode().split("\r\n") if ": " in line)
        status = int(fields.pop("Status", "200" if done.returncode == 0 else "500").split()[0])
        self.reply(status, fields, content)

    def reply(self, status: int, fields: dict[str, str], content: bytes) -> None:
        self.send_response(status)
        for name, value in fields.items():
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    do_GET = do_POST = serve


if __name__ == "__main__":
    seed()
    ThreadingHTTPServer(("0.0.0.0", 8080), Handler).serve_forever()
