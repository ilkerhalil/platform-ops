from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from catalog_kit.digest import package_digest
from conftest import KEY, Registry

from audit_jobs.__main__ import main

IMAGES = {name: "sha256:" + name[0] * 64 for name in ("aaa", "bbb", "ccc", "ddd", "eee")}
API, BOX, CONTROLLER, DOCKET, OTHER = IMAGES.values()


class Cluster:
    """The one Kubernetes call the job makes, answering with pods in the API's shape."""

    def __init__(self) -> None:
        self.pods: dict[str, list[dict[str, Any]]] = {"platform": [], "agent-runs": []}
        cluster = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                namespace = self.path.split("/")[4]
                ok = self.headers["Authorization"] == "Bearer kube-token"
                self.send_response(200 if ok else 401)
                self.end_headers()
                self.wfile.write(json.dumps({"items": cluster.pods[namespace]}).encode())

            def log_message(self, format: str, *args: object) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def add(
        self,
        namespace: str,
        name: str,
        labels: dict[str, str],
        container: str,
        digest: str,
        **env: str,
    ) -> dict[str, Any]:
        pod = {
            "metadata": {"name": name, "namespace": namespace, "labels": labels},
            "spec": {
                "containers": [
                    {
                        "name": container,
                        "image": f"registry.local/x@{digest}",
                        "env": [{"name": k, "value": v} for k, v in env.items()],
                    }
                ]
            },
            "status": {
                "containerStatuses": [{"name": container, "imageID": f"registry.local/x@{digest}"}]
            },
        }
        self.pods[namespace].append(pod)
        return pod


@pytest.fixture
def cluster() -> Iterator[Cluster]:
    value = Cluster()
    yield value
    value.server.shutdown()


APP = "app.kubernetes.io/name"


def deployment(name: str, labels: str, container: str, digest: str) -> str:
    return f"""kind: Deployment
metadata: {{name: {name}}}
spec:
  template:
    metadata: {{labels: {{{labels}}}}}
    spec:
      containers: [{{name: {container}, image: "r/x@{digest}"}}]
"""


def catalog(root: Path, version: str = "1.0.0") -> str:
    agent = root / "agents" / "claim-triage"
    agent.mkdir(parents=True, exist_ok=True)
    (agent / "agent.yaml").write_text(
        f"agent: claim-triage\nversion: {version}\ntenant: acme\n", encoding="utf-8"
    )
    (agent / "prompt.md").write_text("synthetic prompt\n", encoding="utf-8")
    return package_digest(agent)


def test_a_manual_change_is_in_the_next_report(
    registry: Registry,
    cluster: Cluster,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    git = tmp_path / "git"
    digest = catalog(git)
    registry.publish("claim-triage", "1.0.0", digest)

    manifests = tmp_path / "manifests.yaml"
    manifests.write_text(
        "---\n".join(
            deployment(name, labels, container, digest)
            for name, labels, container, digest in (
                ("platform-api", f"{APP}: platform-api", "platform-api", API),
                ("platform-worker", f"{APP}: platform-worker", "platform-worker", API),
                ("docket", "app: agent-registry, component: registry", "registry", DOCKET),
            )
        )
    )
    images = tmp_path / "images.yaml"
    images.write_text(f"box: r/box@{BOX}\n")
    (tmp_path / "kube").mkdir()
    (tmp_path / "kube/token").write_text("kube-token")
    (tmp_path / "docket.key").write_text(KEY)
    for name, value in {
        "AUDIT_DOCKET_URL": registry.url,
        "AUDIT_DOCKET_KEY_FILE": str(tmp_path / "docket.key"),
        "AUDIT_CATALOG_DIR": str(git),
        "AUDIT_MANIFESTS": str(manifests),
        "AUDIT_IMAGES_FILE": str(images),
        "AUDIT_KUBE_URL": cluster.url,
        "AUDIT_KUBE_DIR": str(tmp_path / "kube"),
    }.items():
        monkeypatch.setenv(name, value)

    api = cluster.add("platform", "api-1", {APP: "platform-api"}, "platform-api", API)
    cluster.add("platform", "worker-1", {APP: "platform-worker"}, "platform-worker", API)
    docket = {"app": "agent-registry", "component": "registry"}
    cluster.add("platform", "docket-1", docket, "registry", DOCKET)
    env = {"TENANT": "acme", "AGENT": "claim-triage", "AGENT_VERSION": "1.0.0"}
    box = cluster.add(
        "agent-runs", "box-1", {"app": "agent-box"}, "box", BOX, PACKAGE_DIGEST=digest, **env
    )

    def report() -> tuple[int, list[dict[str, str]]]:
        code = main(["drift"])
        return code, json.loads(capsys.readouterr().out)["findings"]

    assert report() == (0, [])

    # Someone edits the running cluster by hand.
    api["status"]["containerStatuses"][0]["imageID"] = f"registry.local/x@{OTHER}"
    box["spec"]["containers"][0]["env"][0]["value"] = "sha256:" + "0" * 64
    cluster.add("platform", "debug", {"run": "debug"}, "debug", OTHER)
    code, found = report()
    assert code == 1
    assert {(f["kind"], f["subject"]) for f in found} == {
        ("image_differs", "platform/api-1/platform-api"),
        ("box_package_differs", "agent-runs/box-1"),
        ("unknown_pod", "platform/debug"),
    }

    # Git moves on but docket does not; then docket has a version Git does not know.
    cluster.pods = {"platform": [], "agent-runs": []}
    (git / "agents/claim-triage/prompt.md").write_text("changed\n")
    assert [f["kind"] for f in report()[1]] == ["package_differs"]
    catalog(git, "1.1.0")
    assert [f["kind"] for f in report()[1]] == ["version_differs"]
    registry.publish("rogue", "1.0.0", "sha256:" + "1" * 64)
    assert "not_in_catalog" in [f["kind"] for f in report()[1]]


def test_a_job_that_cannot_run_fails_loudly(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    monkeypatch.setenv("AUDIT_DOCKET_KEY_FILE", str(tmp_path / "missing"))
    assert main(["drift"]) == 1
    assert json.loads(capsys.readouterr().out)["ok"] is False
