"""The weekly run: read the failures, ask for causes, cluster, store."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import httpx

from failure_clusters import clusters, sources, state


def run(
    platform: httpx.Client,
    trace_reader: httpx.Client,
    models: sources.Models,
    folder: Path,
    *,
    since: str,
    min_size: int,
    similarity: float,
    workers: int = 4,
) -> dict[str, Any]:
    found = sources.failures(platform, since)

    def cause(failure: sources.Failure) -> tuple[str | None, str]:
        try:
            text = sources.digest(trace_reader, failure.run_id)
        except (httpx.HTTPStatusError, ValueError, KeyError):
            return None, "no digest"
        return models.cause(text), "unreadable model answer"

    with ThreadPoolExecutor(max_workers=workers) as pool:
        answers = list(pool.map(cause, found))
    runs = [f for f, (text, _) in zip(found, answers, strict=True) if text]
    causes = [text for text, _ in answers if text]
    skipped = {f.run_id: why for f, (text, why) in zip(found, answers, strict=True) if not text}
    embeddings = models.embed(causes) if causes else []
    groups = clusters.cluster(embeddings, min_size, similarity)
    # The slow calls are over: the lock is held only to merge.
    with state.update(folder) as stored:
        assigned = clusters.merge(
            stored,
            runs,
            causes,
            groups,
            embedding_model=models.embedding_model,
            similarity=similarity,
        )
        stored["last_run"] = {"since": since, "assignments": assigned, "skipped": skipped}
        return report(stored)


def report(stored: dict[str, Any]) -> dict[str, Any]:
    last = stored.get("last_run", {"since": None, "assignments": {}, "skipped": {}})
    shown = [
        {
            "cluster": key,
            "name": known["name"],
            "count": known["count"],
            "examples": [e["run_id"] for e in known["examples"]],
            "first_seen": {k: known["first"][k] for k in ("agent", "version")},
            "approved_by": known["approved"],
        }
        for key, known in stored.get("clusters", {}).items()
        if known["count"]
    ]
    return {
        "since": last["since"],
        "clusters": sorted(shown, key=lambda c: (-c["count"], c["cluster"])),
        "unclustered": sum(v is None for v in last["assignments"].values()),
        "skipped": last["skipped"],
    }
