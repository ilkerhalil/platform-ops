"""A person approves a cluster; only then are the Jira text and the test candidate written.

No Jira issue is created: the text is for a person to paste. The test candidate is the patch of
`catalog failure draft` (CAT-08), which leaves the expected answer to a person.
"""

import subprocess
from pathlib import Path
from typing import Any

from failure_clusters import state


class ApproveError(Exception):
    pass


def jira_text(key: str, known: dict[str, Any], approver: str) -> str:
    first = known["first"]
    lines = [
        f"Summary: [agent failure {key}] {known['name']}",
        "",
        f"Failed or badly rated runs in the last weekly window: {known['count']}",
        f"First seen: {first['agent']} {first['version']} ({first['at']})",
        f"Cluster approved by: {approver}",
        "",
        "Example runs (causes are written by a model from the trace; check them):",
        *[f"- {e['run_id']} ({e['agent']}): {e['cause']}" for e in known["examples"]],
    ]
    return "\n".join(lines) + "\n"


def draft(catalog_command: str, catalog: Path, key: str, known: dict[str, Any], out: Path) -> Path:
    """The first example run that CAT-08 can turn into a case."""
    problems = []
    for example in known["examples"]:
        patch = out / f"{key}-{example['run_id']}.patch"
        command = [catalog_command, "--root", str(catalog), "failure", "draft"]
        command += [example["agent"], example["run_id"], "--patch", str(patch.resolve())]
        result = subprocess.run(command, capture_output=True, text=True, timeout=300)
        if result.returncode == 0:
            return patch
        problems.append(f"{example['run_id']}: {result.stderr.strip()[-300:]}")
    raise ApproveError("no test candidate could be drafted:\n" + "\n".join(problems))


def approve(
    folder: Path,
    key: str,
    *,
    approver: str,
    out: Path,
    catalog: Path,
    catalog_command: str = "catalog",
) -> list[Path]:
    with state.update(folder) as stored:
        known = stored.get("clusters", {}).get(key)
        if known is None:
            raise ApproveError(f"no cluster {key}")
        known["approved"] = approver
    out.mkdir(parents=True, exist_ok=True)
    text = out / f"{key}-jira.txt"
    text.write_text(jira_text(key, known, approver), encoding="utf-8")
    return [text, draft(catalog_command, catalog, key, known, out)]
