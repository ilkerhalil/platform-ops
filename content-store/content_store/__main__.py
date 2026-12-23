"""`content-store serve` and `content-store retention` (run daily)."""

from __future__ import annotations

import argparse
import logging
import os
import sys
from datetime import UTC, datetime
from pathlib import Path

import uvicorn

from .app import create_app
from .blobs import Blobs
from .config import Settings
from .index import Index
from .retention import Rules, RunFacts, decide, purge


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="content-store", description=__doc__)
    parser.add_argument("command", choices=["serve", "retention"])
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    env = os.environ
    settings = Settings.from_env(env)
    if args.command == "serve":
        uvicorn.run(create_app(settings), host="0.0.0.0", port=settings.port)
        return 0
    # How long and how much is the compliance team's decision: no defaults.
    rules = Rules(
        sample_ratio=float(env["CONTENT_SAMPLE_RATIO"]), max_days=int(env["CONTENT_MAX_DAYS"])
    )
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
    now = datetime.now(UTC)
    facts = RunFacts(env["CONTENT_PLATFORM_URL"], Path(env["CONTENT_PLATFORM_TOKEN_DIR"]))
    decide(index, facts, rules, now)
    runs, objects = purge(index, blobs, rules, now)
    logging.info("removed %d runs and %d objects", runs, objects)
    index.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
