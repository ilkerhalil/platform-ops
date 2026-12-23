"""`policy-bundler serve | once | init-webhook URL | history --tenant T --agent A [--at TS]`."""

from __future__ import annotations

import argparse
import json
import logging
import os
import signal
import sys
import threading
from datetime import UTC, datetime

import httpx

from . import history
from .config import Settings
from .job import Publisher
from .server import EVENTS, Service


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="policy-bundler", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("serve")
    commands.add_parser("once")
    register = commands.add_parser("init-webhook", help="subscribe this service in docket")
    register.add_argument("url")
    lookup = commands.add_parser("history", help="the rules in force at a moment")
    lookup.add_argument("--tenant", required=True)
    lookup.add_argument("--agent", required=True)
    lookup.add_argument("--at", type=datetime.fromisoformat, default=None)
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)

    if args.command == "history":
        with history.connect(os.environ["BUNDLER_DATABASE_URL"]) as conn:
            rows = history.in_force(conn, args.at or datetime.now(UTC), args.tenant, args.agent)
        print(json.dumps(rows, default=str, indent=2))
        return 0 if rows else 1
    settings = Settings.from_env(os.environ)
    if args.command == "init-webhook":
        httpx.put(
            f"{settings.docket_url}/v1/webhooks/policy-bundler",
            headers={"Authorization": f"Bearer {settings.docket_key}"},
            json={
                "url": args.url,
                "secret": settings.webhook_secret,
                "events": list(EVENTS),
                "active": True,
            },
            timeout=20,
        ).raise_for_status()
        return 0
    if args.command == "once":
        publisher = Publisher(settings)
        publisher.run("manual")
        return 0 if publisher.ok else 1
    service = Service(settings)
    done = threading.Event()
    for name in (signal.SIGTERM, signal.SIGINT):
        signal.signal(name, lambda *_: done.set())
    service.start()
    done.wait()
    service.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
