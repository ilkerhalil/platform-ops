"""The expected images against what deploy/render.sh really renders from this repo."""

from __future__ import annotations

import copy
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

from audit_jobs.drift import compare, expected_images

OPS = Path(__file__).parents[2]
HELM = "alpine/helm:3.14.0@sha256:a90798c9c2b671e3546b10db1ae0b845f9abccc9f9ff79b34744a1ba146b67ed"
Rendered = tuple[list[dict[str, Any]], Path, str]


def digest(letter: str) -> str:
    return "sha256:" + letter * 64


def images_file(env: str) -> str:
    ours = ["platform-api", "policy-service", "litellm", "content-store", "policy-bundler"]
    ours += ["trace-reader"]
    ours += ["catalog-mock"] * (env == "test")
    services = {n: {"image": {"repository": f"r/{n}", "digest": digest("a")}} for n in ours}
    return yaml.safe_dump(
        {
            "services": services,
            "docketTag": f"0.10.2@{digest('d')}",
            "box": f"r/box@{digest('b')}",
            "controller": f"r/controller@{digest('c')}",
            "auditJobs": f"r/audit@{digest('e')}",
        }
    )


@pytest.fixture(scope="module", params=["test", "pilot"])
def rendered(request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory) -> Rendered:
    env = request.param
    # A copy of the files render.sh reads, beside the images file that is not in Git.
    root = tmp_path_factory.mktemp(env)
    for path in (
        "platform-ops/deploy",
        "platform-ops/audit-jobs/cronjobs.yaml",
        "agent-registry/ops/k8s/helm",
        "agent-runtime/deploy",
    ):
        source, target = OPS.parent / path, root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        (shutil.copytree if source.is_dir() else shutil.copy)(source, target)
    (root / f"platform-ops/deploy/images-{env}.yaml").write_text(images_file(env))
    # The chart has no default price; a release without one fails.
    with (root / f"platform-ops/deploy/helm/platform/values-{env}.yaml").open("a") as values:
        values.write("""modelPrices: '{"kurum-ici-llm@2026-09": [1.0, 2.0]}'\n""")
    for path in [root, *root.rglob("*")]:
        path.chmod(0o755 if path.is_dir() else 0o644)
    done = subprocess.run(
        ["docker", "run", "--rm", "--memory", "200m", "-v", f"{root}:/src:ro"]
        + ["--entrypoint", "sh", HELM, "/src/platform-ops/deploy/render.sh", env],
        capture_output=True,
        text=True,
    )
    assert done.returncode == 0, done.stderr
    manifests = root / "manifests.yaml"
    manifests.write_text(done.stdout)
    docs = [d for d in yaml.safe_load_all(done.stdout) if d]
    return docs, manifests, f"r/box@{digest('b')}"


def pods(docs: list[dict[str, Any]], box_image: str) -> list[dict[str, Any]]:
    """The pods Kubernetes would make of the manifests, and one box."""
    out = []
    for doc in docs:
        spec = doc.get("spec") or {}
        spec = spec.get("jobTemplate", {}).get("spec", spec)
        if "template" not in spec:
            continue
        template = copy.deepcopy(spec["template"])
        namespace = doc["metadata"].get("namespace") or "platform"
        meta = {"name": doc["metadata"]["name"] + "-x", "namespace": namespace}
        out.append({"metadata": meta | template["metadata"], "spec": template["spec"]})
    box = {"name": "box", "image": box_image}
    meta = {"name": "box-x", "namespace": "agent-runs", "labels": {"app": "agent-box"}}
    out.append({"metadata": meta, "spec": {"containers": [box]}})
    for pod in out:
        pod["status"] = {
            statuses: [{"name": c["name"], "imageID": c["image"]} for c in pod["spec"].get(key, [])]
            for key, statuses in (
                ("containers", "containerStatuses"),
                ("initContainers", "initContainerStatuses"),
            )
        }
    return out


def findings(manifests: Path, box: str, running: list[dict[str, Any]]) -> set[tuple[str, str]]:
    images = expected_images([manifests], box, "platform")
    return {(f.kind, f.subject) for f in compare({}, [], images, running)}


def test_a_correct_deployment_gives_no_finding(rendered: Rendered) -> None:
    docs, manifests, box = rendered
    running = pods(docs, box)
    names = {p["metadata"]["name"] for p in running}
    assert {"audit-drift-x", "audit-archive-x", "platform-api-x", "runtime-controller-x"} <= names
    assert any(p["spec"].get("initContainers") for p in running)
    assert findings(manifests, box, running) == set()


def test_sidecars_count_and_unknown_things_are_found(rendered: Rendered, tmp_path: Path) -> None:
    docs, _, box = rendered
    docs = copy.deepcopy(docs)
    [policy] = [
        d for d in docs if d["kind"] == "Deployment" and d["metadata"]["name"] == "policy-service"
    ]
    containers = policy["spec"]["template"]["spec"]["containers"]
    if len(containers) == 1:
        containers.append({"name": "opa", "image": f"openpolicyagent/opa:1@{digest('f')}"})
    sidecar = containers[1]["name"]
    manifests = tmp_path / "with-sidecar.yaml"
    manifests.write_text(yaml.safe_dump_all(docs))
    running = pods(docs, box)
    assert findings(manifests, box, running) == set()

    by_name = {p["metadata"]["name"]: p for p in running}
    by_name["policy-service-x"]["status"]["containerStatuses"][1]["imageID"] = f"x@{digest('0')}"
    by_name["platform-api-x"]["status"]["initContainerStatuses"][0]["imageID"] = f"x@{digest('0')}"
    by_name["litellm-x"]["spec"]["containers"].append({"name": "shell", "image": "busybox"})
    running.append(
        {
            "metadata": {"name": "stray", "namespace": "platform", "labels": {"run": "stray"}},
            "spec": {"containers": [{"name": "stray", "image": "busybox"}]},
        }
    )
    assert findings(manifests, box, running) == {
        ("image_differs", f"platform/policy-service-x/{sidecar}"),
        ("image_differs", "platform/platform-api-x/migrate"),
        ("unknown_container", "platform/litellm-x/shell"),
        ("unknown_pod", "platform/stray"),
    }
