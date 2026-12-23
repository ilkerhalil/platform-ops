"""Send the synthetic runs through the real Collector and save what Langfuse answers.

Run by record.sh, inside the compose network. Standard library only.
"""

import base64
import hashlib
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

sys.path.insert(0, "/trace-reader/tests")
from scenarios import ALL, Scenario, Sent  # noqa: E402

OUT = Path("/trace-reader/tests/recorded")
AUTH = (
    "Basic "
    + base64.b64encode(f"{os.environ['PUBLIC_KEY']}:{os.environ['SECRET_KEY']}".encode()).decode()
)


def _value(value: Any) -> dict[str, Any]:
    if isinstance(value, bool):
        return {"boolValue": value}
    if isinstance(value, int):
        return {"intValue": str(value)}
    if isinstance(value, float):
        return {"doubleValue": value}
    if isinstance(value, list):
        return {"arrayValue": {"values": [_value(v) for v in value]}}
    return {"stringValue": value}


def _attributes(values: dict[str, Any]) -> list[dict[str, Any]]:
    return [{"key": key, "value": _value(value)} for key, value in values.items()]


def payload(scenario: Scenario, begin: int) -> dict[str, Any]:
    # Langfuse keys an observation by its span id, so ids must differ between traces too.
    def span_id(number: int) -> str:
        return hashlib.sha256(f"{scenario.trace_id} {number}".encode()).hexdigest()[:16]

    def span(number: int, sent: Sent) -> dict[str, Any]:
        attributes = {
            "gen_ai.operation.name": sent.operation,
            "platform.run.id": scenario.run_id,
            **sent.attributes,
        }
        if sent.error:
            attributes["error.type"] = sent.error
        return {
            "traceId": scenario.trace_id,
            "spanId": span_id(number),
            "parentSpanId": "" if number == 1 else span_id(1),
            "name": f"{sent.operation} {sent.name}",
            "startTimeUnixNano": str(begin + int(sent.start * 1e9)),
            "endTimeUnixNano": str(begin + int((sent.start + sent.seconds) * 1e9)),
            "status": {"code": 2} if sent.error else {},
            "attributes": _attributes(attributes),
        }

    resources = [
        {
            "resource": {"attributes": _attributes({"service.name": sent.service})},
            "scopeSpans": [{"spans": [span(number, sent)]}],
        }
        for number, sent in enumerate(scenario.spans, 1)
    ]
    return {"resourceSpans": resources}


def call(url: str, body: bytes | None = None) -> Any:
    headers = {"Content-Type": "application/json", "Authorization": AUTH}
    request = urllib.request.Request(url, data=body, headers=headers)
    with urllib.request.urlopen(request, timeout=30) as reply:
        return json.loads(reply.read() or b"null")


def wait_for_collector() -> None:
    """The Collector has no health check in compose: its image has no shell."""
    for _ in range(60):
        try:
            call("http://otel-collector:4318/v1/traces", b"{}")
            return
        except OSError:
            time.sleep(1)
    raise SystemExit("Collector did not start")


def main() -> None:
    wait_for_collector()
    begin = time.time_ns() - 600_000_000_000
    for scenario in ALL:
        data = json.dumps(payload(scenario, begin)).encode()
        call("http://otel-collector:4318/v1/traces", data)
        (OUT / f"{scenario.key}.sent.json").write_bytes(data)
    deadline = time.monotonic() + 150
    for scenario in ALL:
        while True:
            try:
                trace = call(f"http://langfuse-web:3000/api/public/traces/{scenario.trace_id}")
                if len(trace["observations"]) == len(scenario.spans):
                    break
            except urllib.error.HTTPError as exc:
                if exc.code != 404:
                    raise
            except OSError as exc:  # the web container drops requests while it warms up
                print("retrying:", exc)
            assert time.monotonic() < deadline, f"{scenario.key}: not in Langfuse"
            time.sleep(3)
        (OUT / f"{scenario.key}.json").write_text(
            json.dumps(trace, ensure_ascii=False, separators=(",", ":")) + "\n"
        )
        print("recorded", scenario.key, len(trace["observations"]))


main()
