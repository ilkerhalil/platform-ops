"""Nothing sensitive leaves a real Collector, wherever in a span a service puts it."""

import httpx
from conftest import Collector, wait_for
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
from opentelemetry.proto.common.v1.common_pb2 import AnyValue, ArrayValue, KeyValue, KeyValueList
from platform_contracts import mask_text

TCKN = "10000000146"
IBAN = "TR330006100519786457841326"
IBAN_SPACED = "TR33 0006 1005 1978 6457 8413 26"
CARD = "4111111111111111"
CARD_SPACED = "4111 1111 1111 1111"
PHONE = "05321234567"
BEARER = "Bearer synthetic-token-9f8e7d6c5b"
# Synthetic.
JWT = "eyJhbGciOiJFUzI1NiJ9.eyJzdWIiOiJzeW50aGV0aWMifQ.c3ludGhldGljc2lnbmF0dXJl"  # gitleaks:allow
CONTENT = "SYNTHETIC-MESSAGE please move my money"

# Both must be gone from every byte the Collector sends out.
FORBIDDEN = [
    TCKN, IBAN, IBAN_SPACED, CARD, CARD_SPACED, PHONE,
    "synthetic-token-9f8e7d6c5b", JWT, "SYNTHETIC-MESSAGE", "move my money",
]  # fmt: skip


def value(item: object) -> AnyValue:
    match item:
        case bool():
            return AnyValue(bool_value=item)
        case int():
            return AnyValue(int_value=item)
        case bytes():
            return AnyValue(bytes_value=item)
        case list():
            return AnyValue(array_value=ArrayValue(values=[value(i) for i in item]))
        case dict():
            return AnyValue(kvlist_value=KeyValueList(values=attributes(item)))
        case _:
            return AnyValue(string_value=str(item))


def attributes(items: dict[str, object]) -> list[KeyValue]:
    return [KeyValue(key=key, value=value(item)) for key, item in items.items()]


def request() -> ExportTraceServiceRequest:
    """One span for each place data can hide in; every service name is arbitrary."""
    out = ExportTraceServiceRequest()
    resource = out.resource_spans.add()
    resource.resource.attributes.extend(
        attributes({"service.name": f"svc {CONTENT}", "service.version": TCKN, "host.name": IBAN})
    )
    scope = resource.scope_spans.add()
    scope.scope.name = f"scope {CONTENT}"
    scope.scope.version = "1"
    scope.scope.attributes.extend(attributes({"note": CONTENT}))

    def span(number: int, name: str, attrs: dict[str, object]) -> None:
        item = scope.spans.add(
            trace_id=bytes([1]) * 16,
            span_id=bytes([number]) * 8,
            name=name,
            start_time_unix_nano=1_000_000_000,
            end_time_unix_nano=2_000_000_000,
            attributes=attributes(attrs),
        )
        if number != 1:
            return
        item.trace_state = f"k={TCKN}"
        item.status.code = 2
        item.status.message = f"failed for {TCKN}: {CONTENT}"
        event = item.events.add(name=f"got {CONTENT}", time_unix_nano=1_500_000_000)
        event.attributes.extend(attributes({"exception.message": CONTENT, "error.type": f"{IBAN}"}))
        item.events.add(name=f"card-{CARD}", time_unix_nano=1_500_000_000)

    span(1, f"chat {CONTENT} {TCKN}", {
        "gen_ai.operation.name": "chat",
        "gen_ai.request.model": f"{TCKN},{TCKN},{IBAN}",
        "gen_ai.response.model": CARD_SPACED,
        "gen_ai.provider.name": BEARER,
        "platform.run.id": f"run-{CARD}",
        "gen_ai.input.messages": CONTENT,
        "gen_ai.output.messages": [{"role": "user", "content": CONTENT}],
        "gen_ai.system_instructions": CONTENT,
        "gen_ai.tool.call.arguments": {"iban": IBAN},
        "gen_ai.tool.call.result": CONTENT,
        "authorization": BEARER,
        "custom.note": f"{TCKN} {IBAN}",
        "gen_ai.input.messages_ref": IBAN_SPACED,
        "gen_ai.output.messages_ref": PHONE,
        "error.type": JWT,
    })  # fmt: skip
    span(2, f"GET /customers/{TCKN}/cards/{CARD}", {"platform.run.id": f"+90{PHONE[1:]}"})
    span(3, f"{IBAN}", {"error.type": "sk-synthetic0123456789"})
    span(4, BEARER, {
        "platform.chain": ["ok-agent", TCKN, f"{CONTENT}"],
        "gen_ai.tool.call.id": {"secret": CONTENT},
        "gen_ai.response.model": CONTENT.encode(),
        "gen_ai.conversation.id": [CARD],
        "gen_ai.usage.input_tokens": int(TCKN),
        "gen_ai.usage.output_tokens": int(CARD),
    })  # fmt: skip
    span(5, "has-link", {"platform.run.id": "linked"})
    linked = scope.spans[-1].links.add(trace_id=bytes([2]) * 16, span_id=bytes([2]) * 8)
    linked.trace_state = f"k={TCKN}"
    linked.attributes.extend(attributes({"gen_ai.input.messages": CONTENT, "error.type": CARD}))
    return out


def test_nothing_sensitive_comes_out(collector: Collector) -> None:
    collector.send(request())
    spans = collector.wait_spans(4)
    sent = b"".join(record["body"] for record in collector.requests())
    # The span with links is dropped whole: nothing can clean a link.
    assert sorted(span.span_id[0] for span in spans) == [1, 2, 3, 4]
    for secret in FORBIDDEN + ["sk-synthetic0123456789"]:
        assert secret.encode() not in sent, secret
    metrics = wait_for(lambda: _metrics(collector))
    for secret in FORBIDDEN:
        assert secret not in metrics, secret


def _metrics(collector: Collector) -> str:
    text = httpx.get(collector.metrics).text
    return text if "traces_span_metrics_calls_total" in text else ""


SAMPLES = [TCKN, IBAN, IBAN.lower(), CARD, PHONE, f"+90{PHONE[1:]}", f"a/{TCKN}/b", f"x={CARD};"]
# Right shape, wrong checksum: mask_value keeps these, the Collector cannot tell and masks them.
OVER_MASKED = ["12345678901", "4111111111111112", "order-20261222123456"]
KEPT = [
    "sha256:" + "a1b2c3d4" * 8,
    "0f8fad5b-d9cb-469f-a165-70867728950e",
    "a12345678901f",
    "1234567890",
    "s3://content/sha256/abc",
]


GAP = [f"card{CARD}"]


def test_collector_masks_at_least_what_mask_value_masks(collector: Collector) -> None:
    samples = SAMPLES + OVER_MASKED + KEPT + GAP
    message = ExportTraceServiceRequest()
    scope = message.resource_spans.add().scope_spans.add()
    for number, sample in enumerate(samples, start=1):
        scope.spans.add(
            trace_id=bytes([1]) * 16,
            span_id=number.to_bytes(8),
            name="span",
            attributes=attributes({"error.type": sample}),
        )
    collector.send(message)
    out = {
        int.from_bytes(span.span_id): span.attributes[0].value.string_value
        for span in collector.wait_spans(len(samples))
    }
    result = {sample: out[number] for number, sample in enumerate(samples, start=1)}

    for sample in SAMPLES:
        assert mask_text(sample) != sample and "[MASKED]" in result[sample], sample
    for sample in OVER_MASKED:
        assert mask_text(sample) == sample and "[MASKED]" in result[sample], sample
    for sample in KEPT:
        assert result[sample] == sample == mask_text(sample), sample
    # The documented gap: next to a hex letter a number is taken for part of a digest or id.
    for sample in GAP:
        assert result[sample] == sample != mask_text(sample), sample
