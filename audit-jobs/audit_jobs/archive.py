"""``docket archive-audit``, ``verify-archive``, delivery, and a check of what was delivered before.

docket signs the transparency root, not the archive file: whoever rewrites a delivered file and
its manifest together passes ``verify-archive``. The audit log only grows, so every earlier
delivery must also be the beginning of today's export; this finds such a change, and one in the
database itself.
"""

from __future__ import annotations

import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

LIMIT = 10_000_000


class ArchiveFailed(Exception):
    pass


def _docket(*args: str) -> str:
    done = subprocess.run(
        [sys.executable, "-m", "agent_registry.cli", *args], capture_output=True, text=True
    )
    if done.returncode:
        raise ArchiveFailed(f"docket {args[0]}: {(done.stderr or done.stdout).strip()[-1000:]}")
    return done.stdout


def check_delivered(worm_dir: Path, current: list[bytes]) -> list[str]:
    """Problems of earlier deliveries; ``current`` are the lines exported now."""
    problems = []
    for delivery in sorted(worm_dir.glob("delivery-*")):
        files = list(delivery.glob("*.jsonl"))
        if len(files) != 1:
            problems.append(f"{delivery.name}: the archive file is missing")
            continue
        try:
            _docket("verify-archive", str(files[0]))
        except ArchiveFailed as exc:
            problems.append(f"{delivery.name}: {exc}")
            continue
        lines = files[0].read_bytes().splitlines()
        if lines != current[: len(lines)]:
            problems.append(f"{delivery.name}: differs from the audit log of today")
    return problems


def run(work_dir: Path, worm_dir: Path | None, s3: bool) -> list[str]:
    """Delivers today's archive. Returns what is wrong with earlier ones."""
    if not worm_dir and not s3:
        raise ArchiveFailed("no target: set a WORM directory or an S3 Object Lock bucket")
    work_dir.mkdir(parents=True, exist_ok=True)
    now = datetime.now(UTC)
    out = work_dir / f"audit-{now:%Y%m%dT%H%M%S%f}.jsonl"
    _docket("archive-audit", "--before", now.isoformat(), "--out", str(out), "--limit", str(LIMIT))
    lines = out.read_bytes().splitlines()
    if len(lines) >= LIMIT:
        raise ArchiveFailed(f"the audit log has more than {LIMIT} events")
    _docket("verify-archive", str(out))
    problems = check_delivered(worm_dir, lines) if worm_dir else []
    targets = (["--worm-dir", str(worm_dir)] if worm_dir else []) + (["--s3"] if s3 else [])
    _docket("deliver-archive", str(out), *targets)
    out.unlink()
    out.with_suffix(".manifest.json").unlink()
    return problems
