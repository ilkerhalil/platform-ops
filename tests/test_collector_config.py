"""The Collector config follows the trace contract and every place runs the same Collector."""

import yaml
from conftest import COLLECTOR_IMAGE, ROOT
from platform_contracts import TRACE_CONTRACT

CONFIG = yaml.safe_load((ROOT / "otel/collector.yaml").read_text())
CONTRACT = {key for keys in TRACE_CONTRACT["operations"].values() for key in keys} | set(
    TRACE_CONTRACT["optional"]
)


def test_allow_list_and_type_checks_cover_the_contract() -> None:
    allowed = set(CONFIG["processors"]["redaction"]["allowed_keys"])
    assert allowed >= CONTRACT
    assert not set(TRACE_CONTRACT["forbidden"]) & allowed
    statements = str(CONFIG["processors"]["transform"]["trace_statements"])
    for key in CONTRACT:
        assert f'IsString(span.attributes["{key}"])' in statements, key


def test_order_of_processors_and_langfuse_export() -> None:
    pipeline = CONFIG["service"]["pipelines"]["traces"]
    assert pipeline["processors"] == [
        "memory_limiter", "filter/links", "transform", "redaction", "batch"
    ]  # fmt: skip
    exporter = CONFIG["exporters"]["otlp_http/langfuse"]
    assert exporter["headers"]["x-langfuse-ingestion-version"] == "4"
    assert exporter["sending_queue"]["queue_size"] > 0


def test_one_collector_version_everywhere() -> None:
    _, _, digest = COLLECTOR_IMAGE.partition("@")
    for path in ("local/compose.yaml", "deploy/helm/platform/values.yaml"):
        assert digest in (ROOT / path).read_text(), path
