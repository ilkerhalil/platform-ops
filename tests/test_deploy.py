"""The rules of OPS-04 on the rendered chart, both environments."""

from typing import Any

import pytest
import yaml
from conftest import ROOT, render

BOX_MAY_REACH = {("agentgateway", 8410), ("litellm", 4000), ("otel-collector", 4317),
                 ("otel-collector", 4318)}  # fmt: skip
# Kubernetes service -> (port, its row in CONTRACTS.md)
CONTRACT_PORTS = {
    "platform-api": (8401, "platform-api"),
    "policy-service": (8402, "policy-service"),
    "agentgateway": (8410, "agentgateway"),
    "litellm": (4000, "LiteLLM"),
    "otel-collector": (4317, "OTel Collector"),
}


@pytest.fixture(scope="module", params=["test", "pilot"])
def manifests(request: pytest.FixtureRequest) -> list[dict[str, Any]]:
    return [doc for doc in yaml.safe_load_all(render(request.param)) if doc]


def of_kind(manifests: list[dict[str, Any]], kind: str) -> dict[str, dict[str, Any]]:
    return {doc["metadata"]["name"]: doc for doc in manifests if doc["kind"] == kind}


def test_replicas_budgets_probes_and_digests(manifests: list[dict[str, Any]]) -> None:
    deployments = of_kind(manifests, "Deployment")
    budgets = of_kind(manifests, "PodDisruptionBudget")
    assert set(budgets) == set(deployments) | {"docket", "docket-admission"}
    for name, deployment in deployments.items():
        assert deployment["spec"]["replicas"] >= (3 if name == "agentgateway" else 2), name
        pod = deployment["spec"]["template"]["spec"]
        for container in pod["containers"] + pod.get("initContainers", []):
            image, _, digest = container["image"].partition("@sha256:")
            assert image and len(digest) == 64, container["image"]
            assert container["securityContext"]["readOnlyRootFilesystem"]
        assert all("readinessProbe" in c for c in pod["containers"]), name


def test_boxes_reach_only_gateway_litellm_and_collector(manifests: list[dict[str, Any]]) -> None:
    policies = of_kind(manifests, "NetworkPolicy")
    assert policies["default-deny-ingress"]["spec"] == {
        "podSelector": {}, "policyTypes": ["Ingress"]
    }  # fmt: skip
    boxes = {"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "agent-runs"}}}
    reachable = {
        (name, port["port"])
        for name, policy in policies.items()
        for rule in policy["spec"].get("ingress", [])
        if boxes in rule.get("from", [])
        for port in rule["ports"]
    }
    assert reachable == BOX_MAY_REACH
    services = of_kind(manifests, "Service")
    for name, (port, _) in CONTRACT_PORTS.items():
        assert port in [p["port"] for p in services[name]["spec"]["ports"]], name


def test_no_secret_is_in_the_chart_or_its_values(manifests: list[dict[str, Any]]) -> None:
    assert not of_kind(manifests, "Secret")
    secret_words = ("PASSWORD", "SECRET", "TOKEN", "API_KEY", "DATABASE_URL", "PSEUDONYM")
    for deployment in of_kind(manifests, "Deployment").values():
        for container in deployment["spec"]["template"]["spec"]["containers"]:
            for item in container.get("env", []):
                # A *_FILE setting names a mounted secret file, not the secret.
                if not item["name"].endswith("_FILE"):
                    assert not any(word in item["name"] for word in secret_words), item["name"]


def test_an_image_without_digest_is_refused() -> None:
    with pytest.raises(RuntimeError, match=r"services\.\S+\.image\.repository is required"):
        render("pilot", ours=[])


def test_our_listening_ports_are_those_of_the_contract() -> None:
    contracts = (ROOT / "CONTRACTS.md").read_text()
    for port, name in CONTRACT_PORTS.values():
        row = next(line for line in contracts.splitlines() if line.startswith(f"| {name}"))
        assert str(port) in row, row
