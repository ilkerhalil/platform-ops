"""The network rules and manifests in a real cluster (one k3s container).

Heavy, so it runs only when asked for: `make test-cluster`. The services are stand-ins that listen
on the real ports with the real pod labels; what is tested is who can reach whom.
"""

import json
import os
import subprocess
from collections.abc import Iterator
from typing import Any

import pytest
from conftest import ROOT, docker, render, wait_for

pytestmark = pytest.mark.skipif(not os.environ.get("CLUSTER_TEST"), reason="CLUSTER_TEST not set")

NAME = "platform-ops-k3s"
K3S = "rancher/k3s:v1.30.4-k3s1"
BUSYBOX = "busybox:1.37"
BOX_POLICY = ROOT.parent / "agent-runtime/deploy/networkpolicy.yaml"

# name -> (namespace, labels, listening ports)
PODS: dict[str, tuple[str, dict[str, str], list[int]]] = {
    "platform-api": ("platform", {"app.kubernetes.io/name": "platform-api"}, [8401]),
    "policy-service": ("platform", {"app.kubernetes.io/name": "policy-service"}, [8402, 9402]),
    "agentgateway": ("platform", {"app.kubernetes.io/name": "agentgateway"}, [8410]),
    "litellm": ("platform", {"app.kubernetes.io/name": "litellm"}, [4000]),
    "otel-collector": (
        "platform",
        {"app.kubernetes.io/name": "otel-collector"},
        [4317, 4318, 8889],
    ),
    "docket": ("platform", {"app": "agent-registry", "component": "registry"}, [8100]),
    "box": ("agent-runs", {"app": "agent-box"}, []),
    "other-box": ("agent-runs", {"app": "agent-box"}, [8000]),
    "controller": ("agent-runs", {"app": "runtime-controller"}, []),
    "stranger": ("default", {"app": "stranger"}, []),
    "prometheus": ("monitoring", {"app": "prometheus"}, []),
    "ingress": ("ingress-nginx", {"app": "ingress"}, []),
}

# who -> what it may reach. Everything else in the table above must be refused.
ALLOWED: dict[str, set[tuple[str, int]]] = {
    "box": {("agentgateway", 8410), ("litellm", 4000), ("otel-collector", 4317),
            ("otel-collector", 4318)},
    # Not a box: agent-runtime's egress rules do not apply, our ingress rules do. No entry in
    # this table has other-box:8000: a box accepts no connections.
    "controller": {("agentgateway", 8410), ("litellm", 4000), ("otel-collector", 4317),
                   ("otel-collector", 4318)},
    "agentgateway": {("platform-api", 8401), ("policy-service", 8402), ("policy-service", 9402),
                     ("docket", 8100), ("otel-collector", 4317), ("otel-collector", 4318)},
    "stranger": set(),
    "prometheus": {("otel-collector", 8889), ("docket", 8100)},
    "ingress": {("platform-api", 8401)},
}  # fmt: skip


def kubectl(*args: str, stdin: str | None = None) -> str:
    done = subprocess.run(
        ["docker", "exec", "-i", NAME, "kubectl", *args],
        input=stdin, capture_output=True, text=True, timeout=180,
    )  # fmt: skip
    if done.returncode != 0:
        raise RuntimeError(f"kubectl {' '.join(args)}: {done.stderr}")
    return done.stdout


def pod(name: str) -> dict[str, Any]:
    namespace, labels, ports = PODS[name]
    listen = "".join(f"httpd -p {port}; " for port in ports)
    return {
        "apiVersion": "v1",
        "kind": "Pod",
        "metadata": {"name": f"probe-{name}", "namespace": namespace, "labels": labels},
        "spec": {
            "terminationGracePeriodSeconds": 0,
            "securityContext": {
                "runAsNonRoot": True,
                "runAsUser": 65534,
                "seccompProfile": {"type": "RuntimeDefault"},
            },
            "containers": [
                {
                    "name": "probe",
                    "image": BUSYBOX,
                    "imagePullPolicy": "Never",
                    "command": ["sh", "-c", f"{listen}exec sleep 3600"],
                    "securityContext": {
                        "allowPrivilegeEscalation": False,
                        "capabilities": {"drop": ["ALL"]},
                    },
                }
            ],
        },
    }


@pytest.fixture(scope="module")
def cluster() -> Iterator[None]:
    running = docker("ps", "--filter", f"ancestor={K3S}", "--format", "{{.Names}}").split()
    if running:
        pytest.skip(f"another k3s container is running: {running}")
    docker(
        "run", "-d", "--privileged", "--name", NAME, "--memory", "1500m", K3S, "server",
        "--disable=traefik", "--disable=metrics-server", "--disable=servicelb",
    )  # fmt: skip
    try:
        docker("pull", "-q", BUSYBOX)
        wait_for(lambda: " Ready " in kubectl("get", "nodes"), 120)
        # One platform: a Docker with the containerd store also names those it does not have.
        platform = "linux/" + docker("version", "--format", "{{.Server.Arch}}").strip()
        saved = subprocess.run(
            ["docker", "save", "--platform", platform, BUSYBOX], capture_output=True, check=True
        )
        subprocess.run(
            ["docker", "exec", "-i", NAME, "ctr", "images", "import", "-"],
            input=saved.stdout, check=True, capture_output=True,
        )  # fmt: skip
        for namespace in ("platform", "agent-runs", "monitoring", "ingress-nginx"):
            kubectl("create", "namespace", namespace)
        yield
    finally:
        subprocess.run(["docker", "rm", "-f", "-v", NAME], capture_output=True)


def test_the_cluster_accepts_both_environments(cluster: None) -> None:
    for env in ("pilot", "test"):
        kubectl("apply", "-n", "platform", "--dry-run=server", "-f", "-", stdin=render(env))


def test_only_the_allowed_connections_work(cluster: None) -> None:
    kubectl("apply", "-n", "platform", "-f", "-", stdin=render("test"))
    kubectl("apply", "-f", "-", stdin=BOX_POLICY.read_text())
    pods = {"apiVersion": "v1", "kind": "List", "items": [pod(name) for name in PODS]}
    wait_for(lambda: kubectl("apply", "-f", "-", stdin=json.dumps(pods)), 60)
    for name, (namespace, _, _) in PODS.items():
        kubectl("wait", "-n", namespace, "--for=condition=Ready", f"pod/probe-{name}",
                "--timeout=150s")  # fmt: skip
    ips = {
        name: kubectl("get", "pod", "-n", ns, f"probe-{name}", "-o", "jsonpath={.status.podIP}")
        for name, (ns, _, _) in PODS.items()
    }
    targets = [(name, port) for name, (_, _, ports) in PODS.items() for port in ports]

    def reachable(source: str) -> set[tuple[str, int]]:
        # httpd answers 404 when the connection was allowed.
        script = "".join(
            f"wget -T 2 -q -O /dev/null http://{ips[name]}:{port}/ 2>&1 | grep -q 404 "
            f"&& echo {name} {port} & "
            for name, port in targets
            if name != source
        )
        out = kubectl("exec", "-n", PODS[source][0], f"probe-{source}", "--", "sh", "-c",
                      script + "wait")  # fmt: skip
        return {(line.split()[0], int(line.split()[1])) for line in out.splitlines()}

    # Policies are applied a few seconds after a pod starts.
    wait_for(lambda: reachable("stranger") == set(), 60)
    got = {source: reachable(source) for source in ALLOWED}
    assert got == ALLOWED
    # The box still resolves names: DNS is the fourth thing it may reach.
    name = "kubernetes.default.svc.cluster.local"
    kubectl("exec", "-n", "agent-runs", "probe-box", "--", "nslookup", name)
