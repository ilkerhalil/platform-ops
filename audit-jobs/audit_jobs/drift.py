"""Does what runs match what Git says? Catalog, docket release and pod images are compared."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any, NamedTuple

import httpx
import yaml
from catalog_kit.digest import package_digest

LIVE = {"active", "canary"}
BOX_APP = "agent-box"


class Finding(NamedTuple):
    kind: str
    subject: str
    expected: str
    actual: str


class Release(NamedTuple):
    tenant: str
    agent: str
    version: str
    status: str
    package_digest: str


def catalog_packages(catalog: Path) -> dict[tuple[str, str], tuple[str, str]]:
    """``(tenant, agent) -> (version, package_digest)`` of the checkout."""
    out = {}
    for spec_file in sorted(catalog.glob("agents/*/agent.yaml")):
        spec = yaml.safe_load(spec_file.read_text(encoding="utf-8"))
        out[spec["tenant"], spec["agent"]] = (
            str(spec["version"]),
            package_digest(spec_file.parent),
        )
    if not out:
        raise ValueError(f"no agents in {catalog}: not a catalog checkout")
    return out


def releases(docket: httpx.Client, env: str) -> list[Release]:
    def get(path: str, **params: Any) -> Any:
        response = docket.get(path, params=params)
        response.raise_for_status()
        return response.json()

    out: set[Release] = set()
    offset, total = 0, 1
    while offset < total:
        page = get("/v1/agents", limit=500, offset=offset)
        total, offset = page["total"], offset + 500
        for row in page["agents"]:
            base = f"/v1/agents/{row['tenant']}/{row['name']}"
            for deployment in get(f"{base}/deployments")["deployments"]:
                if deployment["env"] != env or deployment["status"] not in LIVE:
                    continue
                resolved = get(
                    f"{base}/resolve",
                    env=env,
                    region=deployment["region"],
                    version=deployment["semver"],
                )
                out.add(
                    Release(
                        row["tenant"],
                        row["name"],
                        deployment["semver"],
                        deployment["status"],
                        resolved["manifest"].get("package_digest") or "",
                    )
                )
    return sorted(out)


Expected = dict[tuple[str, str], dict[str, str]]  # (namespace, workload) -> container -> image


def _workload(labels: dict[str, str]) -> str:
    if name := labels.get("app.kubernetes.io/name"):
        return name
    return "/".join(filter(None, (labels.get("app"), labels.get("component"))))


def _containers(spec: dict[str, Any]) -> list[dict[str, Any]]:
    keys = ("initContainers", "containers", "ephemeralContainers")
    return [container for key in keys for container in spec.get(key) or []]


def expected_images(manifests: Sequence[Path], box_image: str, namespace: str) -> Expected:
    """Every container of every workload in the rendered manifests (deploy/render.sh), so that
    sidecars, init containers and jobs are covered. ``namespace`` is for manifests without one.
    Boxes are made by runtime-controller, not by a manifest: their image is ``box_image``."""
    expected: Expected = {}
    for path in manifests:
        for doc in yaml.safe_load_all(path.read_text(encoding="utf-8")):
            spec = (doc or {}).get("spec") or {}
            if "jobTemplate" in spec:
                spec = spec["jobTemplate"]["spec"]
            template = spec.get("template")
            if not template:
                continue
            key = (
                doc["metadata"].get("namespace") or namespace,
                _workload(template["metadata"].get("labels") or {}),
            )
            images = expected.setdefault(key, {})
            images.update({c["name"]: c["image"] for c in _containers(template["spec"])})
    if not expected:
        raise ValueError("the manifests hold no workload")
    expected["agent-runs", BOX_APP] = {"box": box_image}
    return expected


def pods(cluster: httpx.Client, namespaces: Sequence[str]) -> list[dict[str, Any]]:
    out = []
    for namespace in namespaces:
        response = cluster.get(f"/api/v1/namespaces/{namespace}/pods")
        response.raise_for_status()
        out += response.json()["items"]
    return out


def compare(
    catalog: dict[tuple[str, str], tuple[str, str]],
    released: Sequence[Release],
    images: Expected,
    running: Sequence[dict[str, Any]],
) -> list[Finding]:
    found: set[Finding] = set()
    for r in released:
        name = f"{r.tenant}/{r.agent}@{r.version}"
        if (r.tenant, r.agent) not in catalog:
            found.add(Finding("not_in_catalog", name, "", r.package_digest))
            continue
        version, digest = catalog[r.tenant, r.agent]
        if r.version != version:
            # A canary is allowed to be ahead or behind; the main release is not.
            if r.status == "active":
                found.add(Finding("version_differs", name, version, r.version))
        elif r.package_digest != digest:
            found.add(Finding("package_differs", name, digest, r.package_digest))

    digests = {(r.tenant, r.agent, r.version): r.package_digest for r in released}
    for pod in running:
        meta, spec = pod["metadata"], pod["spec"]
        workload = _workload(meta.get("labels") or {})
        where = f"{meta['namespace']}/{meta['name']}"
        containers = images.get((meta["namespace"], workload))
        if containers is None:
            found.add(Finding("unknown_pod", where, "", workload))
            continue
        status = pod.get("status") or {}
        ids = {
            s["name"]: s.get("imageID")
            for key in ("initContainerStatuses", "containerStatuses")
            for s in status.get(key) or []
        }
        for container in _containers(spec):
            name, asked = container["name"], container["image"]
            want = containers.get(name)
            if want is None:
                found.add(Finding("unknown_container", f"{where}/{name}", "", asked))
                continue
            _, pinned, digest = want.partition("@")
            # A pinned image is judged by what runs, an unpinned one by what was asked for.
            actual = (ids.get(name) or asked) if pinned else asked
            if not (actual.endswith(digest) if pinned else actual == want):
                found.add(Finding("image_differs", f"{where}/{name}", want, actual))
        if workload != BOX_APP:
            continue
        env = {e["name"]: e.get("value") for e in spec["containers"][0].get("env", [])}
        key = (env.get("TENANT"), env.get("AGENT"), env.get("AGENT_VERSION"))
        released_digest = digests.get(key)  # type: ignore[arg-type]
        if released_digest is not None and env.get("PACKAGE_DIGEST") != released_digest:
            found.add(
                Finding(
                    "box_package_differs",
                    where,
                    released_digest,
                    env.get("PACKAGE_DIGEST") or "",
                )
            )
    return sorted(found)
