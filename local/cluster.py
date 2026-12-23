"""Deploy runtime-controller from ../agent-runtime into the k3s container of compose.yaml.

The platform services stay in compose; k3s sees them as Services without selectors in namespace
`platform`. agent-runtime's manifests and box NetworkPolicy are applied as they are. That policy
selects pods, so one extra policy here allows the same three services by address.
"""

import json
import subprocess
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import httpx

LOCAL = Path(__file__).resolve().parent
STATE = LOCAL / ".state"
RUNTIME = LOCAL.parent.parent / "agent-runtime" / "deploy"
K3S = "platform-local-k3s"
CONTROLLER_IMAGE = "platform-local/runtime-controller:e2e"
BOX_IMAGE = "platform-local/agent-box:e2e"
NODE_PORT = 30403  # platform-api reaches runtime-controller here
# name: (address in compose.yaml, ports, may a box call it)
SERVICES = {
    "agentgateway": ("172.30.57.10", [8410], True),
    "litellm": ("172.30.57.11", [4000], True),
    "otel-collector": ("172.30.57.12", [4317, 4318], True),
    "package-store": ("172.30.57.13", [80], False),
}


def secret_of(env_file: str, key: str) -> str:
    for line in (STATE / f"{env_file}.env").read_text().splitlines():
        name, _, value = line.partition("=")
        if name == key:
            return value.strip("'")
    raise KeyError(key)


def kubectl(*args: str, stdin: str | None = None) -> str:
    done = subprocess.run(
        ["docker", "exec", "-i", K3S, "kubectl", *args],
        input=stdin,
        capture_output=True,
        text=True,
        timeout=300,
    )
    if done.returncode:
        raise RuntimeError(f"kubectl {' '.join(args)}: {done.stderr.strip()}")
    return done.stdout


def apply(objects: Sequence[dict[str, Any]]) -> None:
    body = {"apiVersion": "v1", "kind": "List", "items": list(objects)}
    kubectl("apply", "-f", "-", stdin=json.dumps(body))


def wait_for_cluster() -> None:
    deadline = time.monotonic() + 180
    while True:
        try:
            kubectl("wait", "--for=condition=Ready", "node", "--all", "--timeout=10s")
            kubectl("-n", "kube-system", "rollout", "status", "deploy/coredns", "--timeout=60s")
            return
        except RuntimeError:
            if time.monotonic() > deadline:
                raise
            time.sleep(3)


def import_images() -> None:
    save = subprocess.Popen(["docker", "save", CONTROLLER_IMAGE, BOX_IMAGE], stdout=subprocess.PIPE)
    load = ["docker", "exec", "-i", K3S, "ctr", "-n", "k8s.io", "images", "import", "-"]
    subprocess.run(load, stdin=save.stdout, check=True, stdout=subprocess.DEVNULL, timeout=600)
    if save.wait():
        raise RuntimeError("docker save failed")


def compose_services() -> list[dict[str, Any]]:
    objects: list[dict[str, Any]] = [
        {"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": "platform"}}
    ]
    allowed = []
    for name, (address, ports, for_boxes) in SERVICES.items():
        meta = {"name": name, "namespace": "platform"}
        named = [{"name": f"p{port}", "port": port} for port in ports]
        objects.append(
            {"apiVersion": "v1", "kind": "Service", "metadata": meta, "spec": {"ports": named}}
        )
        subsets = [{"addresses": [{"ip": address}], "ports": named}]
        objects.append(
            {"apiVersion": "v1", "kind": "Endpoints", "metadata": meta, "subsets": subsets}
        )
        if for_boxes:
            to = [{"ipBlock": {"cidr": f"{address}/32"}}]
            allowed.append({"to": to, "ports": [{"protocol": "TCP", "port": p} for p in ports]})
    objects.append(
        {
            "apiVersion": "networking.k8s.io/v1",
            "kind": "NetworkPolicy",
            "metadata": {"name": "agent-box-compose", "namespace": "agent-runs"},
            "spec": {
                "podSelector": {"matchLabels": {"app": "agent-box"}},
                "policyTypes": ["Egress"],
                "egress": allowed,
            },
        }
    )
    return objects


def registry_jwks() -> str:
    """docket's public keys: what a box verifies the manifest and the grant with."""
    key = (STATE / "prometheus" / "docket-audit.key").read_text()
    response = httpx.get(
        "http://127.0.0.1:8100/v1/keys", headers={"Authorization": f"Bearer {key}"}, timeout=10
    )
    return response.raise_for_status().text


def main() -> None:
    wait_for_cluster()
    import_images()
    kubectl("apply", "-f", "-", stdin=(RUNTIME / "namespace.yaml").read_text())
    apply(compose_services())
    kubectl("apply", "-f", "-", stdin=(RUNTIME / "networkpolicy.yaml").read_text())
    secret = {
        "CONTROLLER_SERVICE_TOKEN": secret_of("platform", "PLATFORM_RUNTIME_TOKEN"),
        "CONTROLLER_LITELLM_MASTER_KEY": secret_of("litellm", "LITELLM_MASTER_KEY"),
        "CONTROLLER_REGISTRY_PUBLIC_KEY": registry_jwks(),
    }
    meta = {"name": "runtime-controller", "namespace": "agent-runs"}
    apply([{"apiVersion": "v1", "kind": "Secret", "metadata": meta, "stringData": secret}])

    manifest = (RUNTIME / "controller.yaml").read_text()
    for old, new in (
        ("image: agent-runtime-controller", f"image: {CONTROLLER_IMAGE}"),
        ("value: agent-runtime-box}", f"value: {BOX_IMAGE}}}"),
        # The manifest has price 0; these are the prices in agent-gateway/llm/config.yaml.
        ('"kurum-ici-llm@2026-09": [0.0, 0.0]', '"kurum-ici-llm@2026-09": [1.0, 2.0]'),
    ):
        if old not in manifest:
            raise RuntimeError(f"controller.yaml no longer has {old!r}")
        manifest = manifest.replace(old, new)
    kubectl("apply", "-f", "-", stdin=manifest)
    port = {"port": 8403, "targetPort": 8403, "nodePort": NODE_PORT}
    patch = json.dumps({"spec": {"type": "NodePort", "ports": [port]}})
    kubectl("-n", "agent-runs", "patch", "service", "runtime-controller", "-p", patch)
    kubectl("-n", "agent-runs", "rollout", "restart", "deploy/runtime-controller")
    kubectl("-n", "agent-runs", "rollout", "status", "deploy/runtime-controller", "--timeout=180s")
    print("runtime-controller is running in k3s")


if __name__ == "__main__":
    main()
