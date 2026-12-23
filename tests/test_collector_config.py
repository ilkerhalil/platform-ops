"""The Collector config follows the trace contract and every place runs the same Collector."""

import yaml
from conftest import COLLECTOR_IMAGE, ROOT
from platform_contracts import TRACE_CONTRACT

CONFIG = yaml.safe_load((ROOT / "otel/collector.yaml").read_text())
DYNATRACE = yaml.safe_load((ROOT / "otel/dynatrace.yaml").read_text())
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


def test_order_of_processors_and_bounded_exports() -> None:
    order = ["memory_limiter", "filter/links", "filter/events", "transform", "redaction", "batch"]
    assert CONFIG["service"]["pipelines"]["traces"]["processors"] == order
    queue = CONFIG["exporters"]["elasticsearch"]["sending_queue"]
    assert queue["sizer"] == "items" and queue["queue_size"] > 0


def test_dynatrace_only_adds_to_the_config_and_narrows_it() -> None:
    """Lists are replaced when two configs are merged, so it must define pipelines of its own,
    which run every processor of the main one first."""
    traces = DYNATRACE["service"]["pipelines"]["traces/dynatrace"]["processors"]
    base = CONFIG["service"]["pipelines"]["traces"]["processors"]
    assert traces == base[:-1] + ["redaction/health", "batch"]
    assert not set(DYNATRACE["service"]["pipelines"]) & set(CONFIG["service"]["pipelines"])
    for section in ("processors", "connectors", "exporters"):
        assert not set(DYNATRACE.get(section, {})) & set(CONFIG[section]), section
    kept = set(DYNATRACE["processors"]["redaction/health"]["allowed_keys"])
    assert kept < set(CONFIG["processors"]["redaction"]["allowed_keys"])
    assert not {key for key in kept if key.endswith("_ref")}
    main, other = CONFIG["connectors"]["span_metrics"], DYNATRACE["connectors"]
    assert other["span_metrics/dynatrace"]["dimensions"] == main["dimensions"]
    assert other["span_metrics/dynatrace"]["histogram"] == main["histogram"]
    assert "grpc" not in str(DYNATRACE["exporters"])


def test_one_collector_version_everywhere() -> None:
    _, _, digest = COLLECTOR_IMAGE.partition("@")
    for path in ("local/compose.yaml", "deploy/helm/platform/values.yaml"):
        assert digest in (ROOT / path).read_text(), path
