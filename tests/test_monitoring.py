"""Alerts (tested with promtool), dashboards and what is imported from docket."""

import json
import re
from pathlib import Path

import pytest
import yaml
from conftest import ROOT, docker

PROMETHEUS = (
    "prom/prometheus:v3.5.0@sha256:63805ebb8d2b3920190daf1cb14a60871b16fd38bed42b857a3182bc621f4996"
)
MONITORING = ROOT / "deploy/monitoring"
DOCKET_OPS = ROOT.parent / "agent-registry/ops"


def rules(name: str) -> list[dict[str, object]]:
    data = yaml.safe_load((MONITORING / "rules" / name).read_text())
    return [rule for group in data["groups"] for rule in group["rules"]]


def test_alerts_fire_when_they_should(tmp_path: Path) -> None:
    platform = yaml.safe_load((MONITORING / "rules/platform.yml").read_text())
    # promtool compares annotations word for word; they are checked separately below.
    for rule in platform["groups"][0]["rules"]:
        del rule["annotations"]
    (tmp_path / "rules").mkdir()
    (tmp_path / "rules/platform.yml").write_text(yaml.safe_dump(platform))
    (tmp_path / "alerts_test.yml").write_text((ROOT / "tests/alerts_test.yml").read_text())
    tmp_path.chmod(0o755)
    docker(
        "run", "--rm", "--memory", "200m", "--entrypoint", "promtool",
        "-v", f"{tmp_path}:/m:ro", "-w", "/m", PROMETHEUS, "test", "rules", "alerts_test.yml",
    )  # fmt: skip


def test_job_alerts_are_valid_rules() -> None:
    docker(
        "run", "--rm", "--memory", "200m", "--entrypoint", "promtool",
        "-v", f"{MONITORING / 'rules'}:/m:ro", PROMETHEUS, "check", "rules", "/m/jobs.yml",
    )  # fmt: skip


def test_every_alert_says_what_to_do() -> None:
    for rule in rules("platform.yml") + rules("jobs.yml"):
        assert rule["annotations"]["runbook"], rule["alert"]  # type: ignore[index]


@pytest.mark.skipif(not DOCKET_OPS.exists(), reason="agent-registry is not checked out")
def test_docket_alerts_and_dashboard_are_imported_unchanged() -> None:
    assert (MONITORING / "rules/docket.yml").read_text() == (
        DOCKET_OPS / "prometheus/alerts.yml"
    ).read_text()
    assert (MONITORING / "dashboards/docket.json").read_text() == (
        DOCKET_OPS / "grafana/dashboard.json"
    ).read_text()


def test_dashboard_and_alerts_ask_only_for_metrics_that_are_produced() -> None:
    queries = (ROOT / "otel/platform-metrics.yaml").read_text()
    produced = set(re.findall(r"metric_name: (\w+)", queries))
    dashboard = json.loads((MONITORING / "dashboards/platform.json").read_text())
    exprs = [t["expr"] for panel in dashboard["panels"] for t in panel["targets"]]
    exprs += [str(rule["expr"]) for rule in rules("platform.yml")]
    used = set(re.findall(r"\bplatform_\w+(?=[{ )\[]|$)", " ".join(exprs)))
    used -= set(re.findall(r"platform_policy_\w+", " ".join(exprs)))  # span attribute labels
    assert used <= produced, used - produced
    assert "platform_cost_month_usd" in used
