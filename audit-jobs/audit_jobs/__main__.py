"""``audit-jobs drift`` and ``audit-jobs archive``, each run daily.

Both print one JSON report and exit 1 when something is wrong, which fails the CronJob and
raises its alert.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import httpx
import yaml

from . import archive, drift


def run_drift(env: Mapping[str, str]) -> list[Any]:
    key = Path(env["AUDIT_DOCKET_KEY_FILE"]).read_text().strip()
    account = Path(env.get("AUDIT_KUBE_DIR", "/var/run/secrets/kubernetes.io/serviceaccount"))
    token = (account / "token").read_text().strip()
    ca = account / "ca.crt"
    with (
        httpx.Client(
            base_url=env["AUDIT_DOCKET_URL"],
            headers={"Authorization": f"Bearer {key}"},
            timeout=30,
        ) as docket,
        httpx.Client(
            base_url=env.get("AUDIT_KUBE_URL", "https://kubernetes.default.svc"),
            headers={"Authorization": f"Bearer {token}"},
            verify=str(ca) if ca.exists() else True,
            timeout=30,
        ) as cluster,
    ):
        found = drift.compare(
            drift.catalog_packages(Path(env["AUDIT_CATALOG_DIR"])),
            drift.releases(docket, env.get("AUDIT_ENV", "pilot")),
            drift.expected_images(
                [Path(p) for p in env["AUDIT_MANIFESTS"].split(":")],
                yaml.safe_load(Path(env["AUDIT_IMAGES_FILE"]).read_text())["box"],
                env.get("AUDIT_NAMESPACE", "platform"),
            ),
            drift.pods(cluster, env.get("AUDIT_NAMESPACES", "platform,agent-runs").split(",")),
        )
    return [f._asdict() for f in found]


def run_archive(env: Mapping[str, str]) -> list[Any]:
    worm = env.get("AUDIT_WORM_DIR")
    return list(
        archive.run(
            Path(env.get("AUDIT_WORK_DIR", "/tmp/audit")),
            Path(worm) if worm else None,
            bool(env.get("WORM_S3_BUCKET")),
        )
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="audit-jobs", description=__doc__)
    parser.add_argument("job", choices=["drift", "archive"])
    job = parser.parse_args(argv).job
    try:
        findings = {"drift": run_drift, "archive": run_archive}[job](os.environ)
    except Exception as exc:  # a job that cannot run must be as loud as a finding
        print(json.dumps({"job": job, "ok": False, "error": f"{type(exc).__name__}: {exc}"}))
        return 1
    print(json.dumps({"job": job, "ok": not findings, "findings": findings}, indent=2))
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
