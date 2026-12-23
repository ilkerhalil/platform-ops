"""`iz goster <run_id>`: a client of the HTTP API, so it sees exactly what its token may see."""

import argparse
import os
import sys
from pathlib import Path

import httpx


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="iz", description="Bir çalışmanın izini oku.")
    commands = parser.add_subparsers(dest="command", required=True)
    show = commands.add_parser("goster", help="özet kart ve adım listesi")
    show.add_argument("run_id")
    show.add_argument("--adim", type=int, help="tek adımın içeriği")
    show.add_argument(
        "--url", default=os.environ.get("IZ_URL", "http://127.0.0.1:8405"), help="IZ_URL"
    )
    args = parser.parse_args(argv)
    token = os.environ.get("IZ_TOKEN", "")
    if not token and os.environ.get("IZ_TOKEN_FILE"):
        token = Path(os.environ["IZ_TOKEN_FILE"]).read_text().strip()
    if not token:
        print("IZ_TOKEN ya da IZ_TOKEN_FILE gerekli (kurum OIDC token'ı).", file=sys.stderr)
        return 2
    path = f"/v1/runs/{args.run_id}/" + ("digest" if args.adim is None else f"steps/{args.adim}")
    try:
        reply = httpx.get(
            args.url.rstrip("/") + path,
            headers={"Authorization": f"Bearer {token}"},
            timeout=60,
        )
        body = reply.json()
    except (httpx.HTTPError, ValueError):
        print("Trace okuyucuya ulaşılamıyor.", file=sys.stderr)
        return 1
    if reply.status_code != 200:
        error = body.get("error", {})
        print(f"Hata {reply.status_code}: {error.get('message', '?')}", file=sys.stderr)
        return 1
    print(body["text"])
    return 0
