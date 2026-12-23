"""HDBSCAN over the cause vectors, and the identity of a cluster from one week to the next."""

from dataclasses import dataclass
from typing import Any

import numpy as np
from numpy.typing import NDArray
from sklearn.cluster import HDBSCAN

from failure_clusters.sources import Failure

EXAMPLES = 3
Vectors = NDArray[np.float64]


@dataclass(frozen=True)
class Group:
    members: list[int]  # indexes, the most typical first
    centroid: Vectors  # unit length


def _unit(vectors: Vectors) -> Vectors:
    norms = np.linalg.norm(vectors, axis=-1, keepdims=True)
    unit: Vectors = vectors / np.where(norms == 0, 1, norms)
    return unit


def _group(vectors: Vectors, members: list[int]) -> Group:
    centroid = _unit(vectors[members].mean(axis=0))
    return Group(sorted(members, key=lambda i: (-float(vectors[i] @ centroid), i)), centroid)


def _labels(vectors: Vectors, min_size: int, *, single: bool) -> list[int]:
    model = HDBSCAN(min_cluster_size=min_size, allow_single_cluster=single, copy=True)
    return [int(label) for label in model.fit_predict(vectors)]


def cluster(embeddings: list[list[float]], min_size: int, similarity: float) -> list[Group]:
    """Groups of at least `min_size`; the rest stays unclustered."""
    if len(embeddings) < min_size:
        return []
    vectors = _unit(np.asarray(embeddings, dtype=np.float64))
    labels = _labels(vectors, min_size, single=False)
    groups = [
        _group(vectors, [i for i, found in enumerate(labels) if found == label])
        for label in sorted(set(labels) - {-1})
    ]
    if groups:
        return groups
    # HDBSCAN never answers "one cluster" unasked, so a week with one kind of failure would
    # show nothing. Ask for it, and keep only members that really are alike.
    labels = _labels(vectors, min_size, single=True)
    members = [i for i, label in enumerate(labels) if label == 0]
    if not members:
        return []
    centroid = _group(vectors, members).centroid
    members = [i for i in members if float(vectors[i] @ centroid) >= similarity]
    return [_group(vectors, members)] if len(members) >= min_size else []


def merge(
    state: dict[str, Any],
    runs: list[Failure],
    causes: list[str],
    groups: list[Group],
    *,
    embedding_model: str,
    similarity: float,
) -> dict[str, str | None]:
    """Put this week's groups into the stored clusters. Returns run id -> cluster id.

    A group takes the identity (id, name, approval) of the stored cluster with the closest
    centroid, one to one, if the cosine similarity reaches `similarity`.
    """
    clusters: dict[str, Any] = state.setdefault("clusters", {})
    for known in clusters.values():
        known["count"] = 0
    comparable = state.get("embedding_model") == embedding_model
    pairs = sorted(
        (
            (float(group.centroid @ np.asarray(known["centroid"])), number, key)
            for number, group in enumerate(groups)
            for key, known in clusters.items()
            if comparable and len(known["centroid"]) == len(group.centroid)
        ),
        reverse=True,
    )
    matched: dict[int, str] = {}
    for score, number, key in pairs:
        if score >= similarity and number not in matched and key not in matched.values():
            matched[number] = key

    assigned: dict[str, str | None] = {run.run_id: None for run in runs}
    for number, group in enumerate(groups):
        key = matched.get(number, "")
        if not key:
            state["next_id"] = state.get("next_id", 0) + 1
            key = f"C{state['next_id']}"
            clusters[key] = {"name": causes[group.members[0]], "approved": None, "first": None}
        known = clusters[key]
        members = [runs[i] for i in group.members]
        earliest = min(members, key=lambda run: (run.at, run.run_id))
        if known["first"] is None or earliest.at < known["first"]["at"]:
            known["first"] = {
                "agent": earliest.agent, "version": earliest.version, "at": earliest.at
            }  # fmt: skip
        known["centroid"] = group.centroid.tolist()
        known["count"] = len(members)
        known["examples"] = [
            {"run_id": runs[i].run_id, "agent": runs[i].agent, "cause": causes[i]}
            for i in group.members[:EXAMPLES]
        ]
        assigned.update({run.run_id: key for run in members})
    if not comparable:
        # Centroids of another embedding model cannot be matched ever again.
        for known in clusters.values():
            if not known["count"]:
                known["centroid"] = []
    state["embedding_model"] = embedding_model
    return assigned
