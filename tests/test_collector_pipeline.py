"""A trace sent the way services send it arrives complete, renamed and in the contract."""

import json
import time
from typing import Any

import httpx
import pytest
from conftest import ROOT, Collector, wait_for
from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter as GrpcExporter
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter as HttpExporter
from opentelemetry.proto.trace.v1.trace_pb2 import Span
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SpanExporter
from platform_contracts import TraceContractError, validate_span

EXAMPLE: list[dict[str, Any]] = json.loads((ROOT / "tests/example_trace.json").read_text())


def plain(value: Any) -> Any:
    kind = value.WhichOneof("value")
    if kind == "array_value":
        return [plain(item) for item in value.array_value.values]
    return getattr(value, kind)


def attributes(span: Span) -> dict[str, Any]:
    return {item.key: plain(item.value) for item in span.attributes}


def export(exporter: SpanExporter, spans: list[dict[str, Any]]) -> None:
    provider = TracerProvider()
    provider.add_span_processor(BatchSpanProcessor(exporter))
    tracer = provider.get_tracer("test")
    with tracer.start_as_current_span("root " + spans[0]["name"].split()[0]) as root:
        root.set_attributes(spans[0]["attributes"])
        for item in spans[1:]:
            with tracer.start_as_current_span(item["name"]) as span:
                span.set_attributes(item["attributes"])
    provider.shutdown()


@pytest.mark.parametrize("protocol", ["grpc", "http"])
def test_example_trace_is_valid_after_the_collector(collector: Collector, protocol: str) -> None:
    exporter = (
        GrpcExporter(endpoint=f"http://{collector.grpc}", insecure=True)
        if protocol == "grpc"
        else HttpExporter(endpoint=f"{collector.http}/v1/traces")
    )
    export(exporter, EXAMPLE)
    spans = {attributes(s)["gen_ai.operation.name"]: s for s in collector.wait_spans(3)}

    for span in spans.values():
        validate_span(attributes(span))
    for sent in EXAMPLE:
        got = attributes(spans[sent["attributes"]["gen_ai.operation.name"]])
        expected = dict(sent["attributes"])
        if "platform.chain" in expected:
            expected["platform.chain"] = '["claim-triage"]'
        assert expected.items() <= got.items()
    root, chat, tool = spans["invoke_agent"], spans["chat"], spans["execute_tool"]
    assert chat.parent_span_id == tool.parent_span_id == root.span_id
    assert root.start_time_unix_nano <= chat.start_time_unix_nano <= tool.start_time_unix_nano
    assert [s.name for s in (root, chat, tool)] == [s["name"] for s in EXAMPLE]
    assert attributes(root)["langfuse.session.id"] == "run_01synthetic"
    assert attributes(root)["langfuse.trace.metadata.agent_name"] == "claim-triage"
    assert attributes(root)["langfuse.trace.metadata.agent_version"] == "1.0.0"

    request = collector.requests()[0]
    assert request["path"] == "/v1/traces"
    assert request["headers"]["x-langfuse-ingestion-version"] == "4"
    assert request["headers"]["authorization"] == "Basic c3ludGhldGlj"


def test_missing_required_field_is_still_missing_and_rejected(collector: Collector) -> None:
    broken = {**EXAMPLE[2], "attributes": dict(EXAMPLE[2]["attributes"])}
    del broken["attributes"]["platform.policy.decision"]
    export(HttpExporter(endpoint=f"{collector.http}/v1/traces"), [broken])
    [span] = collector.wait_spans(1)
    with pytest.raises(TraceContractError, match="platform.policy.decision"):
        validate_span(attributes(span))


def test_old_runner_names_become_contract_names(collector: Collector) -> None:
    old = {
        "name": "model.call",
        "attributes": {
            "runner.span.name": "model.call",
            "runner.run_id": "run_01synthetic",
            "runner.model.name": "local-model",
            "runner.gen_ai.usage.prompt_tokens": 7,
            "runner.gen_ai.usage.completion_tokens": 3,
            "runner.budget.cost_usd": 0.5,
            "runner.error": "boom",
        },
    }
    export(HttpExporter(endpoint=f"{collector.http}/v1/traces"), [old])
    [span] = collector.wait_spans(1)
    got = attributes(span)
    validate_span(got)
    assert got == {
        "gen_ai.operation.name": "chat",
        "gen_ai.request.model": "local-model",
        "gen_ai.usage.input_tokens": 7,
        "gen_ai.usage.output_tokens": 3,
        "platform.run.id": "run_01synthetic",
        "platform.cost.usd": 0.5,
    }
    assert span.name == "chat local-model"


def test_monitoring_output_has_counts_errors_and_durations_only(collector: Collector) -> None:
    export(HttpExporter(endpoint=f"{collector.http}/v1/traces"), EXAMPLE)

    def metrics() -> str:
        text = httpx.get(collector.metrics).text
        return text if "traces_span_metrics_calls_total" in text else ""

    text = wait_for(metrics)
    assert "traces_span_metrics_duration_seconds_bucket" in text
    denial = next(line for line in text.splitlines() if 'platform_policy_decision="deny"' in line)
    assert (
        'platform_policy_rule="3"' in denial and 'gen_ai_tool_name="card.get_statement"' in denial
    )
    assert "run_01synthetic" not in text and "sub_5f0c2a9e" not in text


def test_without_langfuse_senders_are_not_held_back(lonely_collector: Collector) -> None:
    started = time.monotonic()
    for _ in range(20):
        export(HttpExporter(endpoint=f"{lonely_collector.http}/v1/traces", timeout=2), EXAMPLE)
    assert time.monotonic() - started < 10
    assert httpx.post(f"{lonely_collector.http}/v1/traces", json={}).status_code == 200


def test_agent_finishes_when_the_collector_is_down() -> None:
    """The SDK setup of our services: spans are sent in the background and may be lost."""
    started = time.monotonic()
    provider = TracerProvider()
    provider.add_span_processor(
        BatchSpanProcessor(HttpExporter(endpoint="http://127.0.0.1:9/v1/traces", timeout=1))
    )
    with provider.get_tracer("test").start_as_current_span("chat local-model"):
        finished = True
    assert finished and time.monotonic() - started < 0.5
    provider.shutdown()
