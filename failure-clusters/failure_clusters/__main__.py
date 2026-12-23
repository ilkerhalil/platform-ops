"""`failure-clusters run | show | approve | compare`."""

import argparse
import json
import os
import sys
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx

from failure_clusters import approve, compare, job, sources, state


def run_job(env: Mapping[str, str], folder: Path, days: int) -> dict[str, object]:
    bearer = {"Authorization": f"Bearer {env['PLATFORM_API_TOKEN']}"}
    llm = env["LLM_BASE_URL"].rstrip("/").removesuffix("/v1") + "/v1/"
    since = (datetime.now(UTC) - timedelta(days=days)).isoformat(timespec="seconds")
    with (
        httpx.Client(base_url=env["PLATFORM_API_URL"], headers=bearer, timeout=60) as platform,
        httpx.Client(base_url=env["TRACE_READER_URL"], headers=bearer, timeout=120) as reader,
        httpx.Client(
            base_url=llm, headers={"Authorization": f"Bearer {env['LLM_KEY']}"}, timeout=120
        ) as model,
    ):
        return job.run(
            platform,
            reader,
            sources.Models(model, env["SUMMARY_MODEL"], env["EMBEDDING_MODEL"]),
            folder,
            since=since,
            min_size=int(env.get("CLUSTER_MIN_SIZE", "3")),
            similarity=float(env.get("CLUSTER_SIMILARITY", "0.8")),
        )


def parser() -> argparse.ArgumentParser:
    main_parser = argparse.ArgumentParser(prog="failure-clusters")
    main_parser.add_argument(
        "--state", type=Path, default=Path(os.environ.get("CLUSTER_STATE_DIR", "state"))
    )
    commands = main_parser.add_subparsers(dest="command", required=True)
    one = commands.add_parser("run", help="cluster the failures of the last week")
    one.add_argument("--days", type=int, default=7)
    commands.add_parser("show", help="the clusters of the last run")
    one = commands.add_parser("approve", help="write the Jira text and the test candidate")
    one.add_argument("cluster")
    one.add_argument("--by", required=True, help="who approves")
    one.add_argument("--catalog", type=Path, required=True, help="agent-catalog checkout")
    one.add_argument("--out", type=Path, default=Path("approved"))
    one = commands.add_parser("compare", help="agreement with a hand-labelled file")
    one.add_argument("--labels", type=Path, required=True)
    return main_parser


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        if args.command == "run":
            report = run_job(os.environ, args.state, args.days)
            print(json.dumps(report, ensure_ascii=False, indent=1))
            return 1 if report["skipped"] else 0
        if args.command == "show":
            print(json.dumps(job.report(state.read(args.state)), ensure_ascii=False, indent=1))
        elif args.command == "approve":
            for path in approve.approve(
                args.state,
                args.cluster,
                approver=args.by,
                out=args.out,
                catalog=args.catalog,
                catalog_command=os.environ.get("CATALOG_COMMAND", "catalog"),
            ):
                print(path)
        else:
            assigned = state.read(args.state).get("last_run", {}).get("assignments", {})
            print(compare.compare(assigned, compare.read_labels(args.labels)))
    except (approve.ApproveError, httpx.HTTPError, OSError, KeyError, ValueError) as exc:
        print(f"{type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
