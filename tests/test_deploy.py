"""The rules of OPS-04 on the rendered chart, both environments."""

from typing import Any

import pytest
import yaml
from conftest import HELM, ROOT, docker, render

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
        # tool-servers: one replica, its lock orders repeated Jira writes.
        least = {"agentgateway": 3, "tool-servers": 1}.get(name, 2)
        assert deployment["spec"]["replicas"] >= least, name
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


@pytest.mark.parametrize(
    "prices", [None, "", "{}", '{"m": [0.0, 2.0]}', '{"m": [1.0]}', "not json"]
)
def test_a_missing_or_zero_price_fails_the_release(prices: str | None) -> None:
    with pytest.raises(RuntimeError, match="modelPrices"):
        render("pilot", prices=prices)


def test_the_tool_listing_port_is_only_for_policy_service(
    manifests: list[dict[str, Any]],
) -> None:
    rules = of_kind(manifests, "NetworkPolicy")["agentgateway"]["spec"]["ingress"]
    open_to = [r["from"] for r in rules if {"protocol": "TCP", "port": 8411} in r["ports"]]
    assert open_to == [
        [{"podSelector": {"matchLabels": {"app.kubernetes.io/name": "policy-service"}}}]
    ]


def test_our_listening_ports_are_those_of_the_contract() -> None:
    contracts = (ROOT / "CONTRACTS.md").read_text()
    for port, name in CONTRACT_PORTS.values():
        row = next(line for line in contracts.splitlines() if line.startswith(f"| {name}"))
        assert str(port) in row, row


@pytest.mark.parametrize("address", ["", "https://env.example.internal/api/v2/otlp"])
def test_dynatrace_is_added_only_when_an_address_is_set(address: str) -> None:
    rendered = yaml.safe_load_all(render("pilot", extra=(f"--set=dynatrace.endpoint={address}",)))
    deployments = of_kind([doc for doc in rendered if doc], "Deployment")
    for name, extra in (
        ("otel-collector", "dynatrace.yaml"),
        ("platform-metrics", "dynatrace-metrics.yaml"),
    ):
        container = deployments[name]["spec"]["template"]["spec"]["containers"][0]
        assert (f"--config=/config/{extra}" in container["args"]) is bool(address)
        env = {item["name"]: item["value"] for item in container["env"]}
        assert env.get("DYNATRACE_OTLP_ENDPOINT", "") == address
        assert (ROOT / "otel" / extra).is_file()


REGISTRY_CHART = ROOT.parent / "agent-registry/ops/k8s/helm/agent-registry"


@pytest.mark.skipif(not REGISTRY_CHART.exists(), reason="agent-registry is not checked out")
def test_docket_gets_the_callers_catalogue_from_its_chart() -> None:
    flags = (
        "--set registry.callers.configMap=docket-callers",
        '--set-string "registry.podAnnotations.platform/callers-hash=',
    )
    for script in ("deploy.sh", "render.sh"):
        text = (ROOT / "deploy" / script).read_text()
        assert all(flag in text for flag in flags), script
    deploy = (ROOT / "deploy/deploy.sh").read_text()
    assert "kubectl -n platform patch" not in deploy
    assert deploy.index("configmap docket-callers") < deploy.index("helm upgrade --install docket")
    out = docker(
        "run", "--rm", "--memory", "200m", "-v", f"{REGISTRY_CHART}:/chart:ro",
        "-v", f"{ROOT}/deploy:/deploy:ro", HELM,
        "template", "docket", "/chart", "-n", "platform", "-f", "/deploy/docket-values.yaml",
        "--set", "registry.callers.configMap=docket-callers",
        "--set-string", "registry.podAnnotations.platform/callers-hash=synthetic",
    )  # fmt: skip
    pod = of_kind([d for d in yaml.safe_load_all(out) if d], "Deployment")["docket-registry"]
    template = pod["spec"]["template"]
    assert template["metadata"]["annotations"]["platform/callers-hash"] == "synthetic"
    [volume] = [v for v in template["spec"]["volumes"] if v["name"] == "callers"]
    assert volume["configMap"]["name"] == "docket-callers"
    [mount] = [
        m for m in template["spec"]["containers"][0]["volumeMounts"] if m["name"] == "callers"
    ]
    assert mount["mountPath"] == "/app/catalogs/callers.yaml"
