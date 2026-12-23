"""Agreement of the last run's clusters with hand labels: adjusted Rand index and a table."""

import json
from collections import Counter
from pathlib import Path

from sklearn.metrics import adjusted_rand_score


def read_labels(path: Path) -> dict[str, str]:
    """JSONL of {"run_id", "label"}; lines starting with # are comments."""
    labels: dict[str, str] = {}
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip() or line.startswith("#"):
            continue
        row = json.loads(line)
        if row["run_id"] in labels:
            raise ValueError(f"{path.name}:{number}: {row['run_id']} is labelled twice")
        labels[row["run_id"]] = str(row["label"])
    return labels


def compare(assigned: dict[str, str | None], labels: dict[str, str]) -> str:
    shared = sorted(set(assigned) & set(labels))
    if len(shared) < 2:
        raise ValueError(f"only {len(shared)} labelled runs are in the last weekly run")
    # An unclustered run is a group of its own: leaving runs out must not look like agreement.
    found = [assigned[run] or f"single:{run}" for run in shared]
    score = adjusted_rand_score([labels[run] for run in shared], found)

    counts = Counter((labels[run], assigned[run] or "none") for run in shared)
    rows = sorted({label for label, _ in counts})
    columns = sorted({column for _, column in counts}, key=lambda c: (c == "none", c))
    width = max(len("hand label"), *map(len, rows))
    table = [" | ".join(["hand label".ljust(width), *columns])]
    table += [
        " | ".join([row.ljust(width), *(str(counts[row, c]).rjust(len(c)) for c in columns)])
        for row in rows
    ]
    return "\n".join(
        [
            f"runs compared: {len(shared)} (labelled {len(labels)}, in the run {len(assigned)})",
            f"adjusted Rand index: {score:.3f}",
            "",
            *table,
        ]
    )
