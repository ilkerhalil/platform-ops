import base64
import json
import subprocess
import time
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import pytest
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
from opentelemetry.proto.common.v1.common_pb2 import AnyValue, KeyValue
from opentelemetry.proto.trace.v1.trace_pb2 import Span

ROOT = Path(__file__).resolve().parents[1]
COLLECTOR_IMAGE = (
    "otel/opentelemetry-collector-contrib:0.167.0"
    "@sha256:f563e1c93442c64c14b6922c9ec92ef611b74af509987e17014e685d64f2b8d0"
)
HELM = "alpine/helm:3.14.0@sha256:a90798c9c2b671e3546b10db1ae0b845f9abccc9f9ff79b34744a1ba146b67ed"
PYTHON_IMAGE = (
    "python:3.12-slim@sha256:d348349087e79cfc52b4a3eda389c62ff9cee8f71f01cafb9e0f4e3e7eb70c14"
)


def docker(*args: str) -> str:
    done = subprocess.run(["docker", *args], capture_output=True, text=True, timeout=300)
    if done.returncode != 0:
        raise RuntimeError(f"docker {args[0]} failed: {done.stderr}")
    return done.stdout


PRICES = '{"kurum-ici-llm@2026-09": [1.0, 2.0]}'


def render(
    env: str,
    ours: list[str] | None = None,
    prices: str | None = PRICES,
    extra: tuple[str, ...] = (),
) -> str:
    """The chart as it is installed, with made-up digests for our unpublished images."""
    digest = "sha256:" + "0" * 64
    if ours is None:
        ours = [
            "platform-api",
            "policy-service",
            "litellm",
            "content-store",
            "policy-bundler",
            "trace-reader",
        ]
        ours += ["catalog-mock"] * (env == "test")
    sets = [
        f"--set=services.{name}.image.repository=registry.invalid/{name},"
        f"services.{name}.image.digest={digest}"
        for name in ours
    ]
    if prices is not None:
        sets.append(f"--set-literal=modelPrices={prices}")
    return docker(
        "run", "--rm", "--memory", "200m", "-v", f"{ROOT}/deploy:/deploy:ro", HELM,
        "template", "platform", "/deploy/helm/platform", "-n", "platform",
        "-f", f"/deploy/helm/platform/values-{env}.yaml", *sets, *extra,
    )  # fmt: skip


def wait_for(check: Callable[[], Any], seconds: float = 30) -> Any:
    deadline = time.monotonic() + seconds
    while True:
        try:
            result = check()
            if result:
                return result
        except (httpx.HTTPError, RuntimeError):
            pass
        if time.monotonic() > deadline:
            raise TimeoutError(f"condition not met in {seconds}s")
        time.sleep(0.2)


def published(container: str, port: int) -> str:
    return docker("port", container, str(port)).splitlines()[0].rsplit(":", 1)[1]


def _value(item: Any) -> AnyValue:
    match item:
        case bool():
            return AnyValue(bool_value=item)
        case int():
            return AnyValue(int_value=item)
        case float():
            return AnyValue(double_value=item)
        case _:
            return AnyValue(string_value=item)


def _span(document: dict[str, Any]) -> Span:
    """A document of the Elasticsearch exporter as the span it was, so tests read one shape."""
    # "<ms>.<ns>" with the ns not padded to six digits: only the milliseconds can be read back,
    # which is also what Elasticsearch keeps of it.
    start = int(document["@timestamp"].split(".")[0]) * 1_000_000
    return Span(
        trace_id=bytes.fromhex(document["trace_id"]),
        span_id=bytes.fromhex(document["span_id"]),
        parent_span_id=bytes.fromhex(document.get("parent_span_id", "")),
        name=document["name"],
        start_time_unix_nano=start,
        end_time_unix_nano=start + int(document["duration"]),
        attributes=[
            KeyValue(key=k, value=_value(v)) for k, v in document.get("attributes", {}).items()
        ],
    )


def records(container: str) -> list[dict[str, Any]]:
    """What a stand-in received."""
    lines = [json.loads(line) for line in docker("logs", container).splitlines()]
    return [{**r, "body": base64.b64decode(r["body"])} for r in lines]


@dataclass
class Collector:
    http: str
    grpc: str
    metrics: str
    elastic: str | None
    dynatrace: str | None

    def send(self, request: ExportTraceServiceRequest) -> None:
        response = httpx.post(
            f"{self.http}/v1/traces",
            content=request.SerializeToString(),
            headers={"Content-Type": "application/x-protobuf"},
            timeout=10,
        )
        response.raise_for_status()

    def requests(self) -> list[dict[str, Any]]:
        """What Elasticsearch received."""
        assert self.elastic
        return records(self.elastic)

    def spans(self) -> list[Span]:
        return [
            _span(json.loads(line))
            for record in self.requests()
            for line in record["body"].splitlines()[1::2]
        ]

    def wait_spans(self, count: int) -> list[Span]:
        def enough() -> list[Span] | None:
            spans = self.spans()
            return spans if len(spans) >= count else None

        result: list[Span] = wait_for(enough)
        return result


def start_collector(elastic: bool = True, dynatrace: bool | None = None) -> Iterator[Collector]:
    """The real config with stand-ins behind it; False: that backend is configured but dead.
    dynatrace None: not configured, so dynatrace.yaml is not loaded."""
    name = f"platform-ops-test-{uuid.uuid4().hex[:8]}"
    containers = [f"{name}-collector"]
    docker("network", "create", name)
    try:
        sinks: dict[str, str | None] = {"elastic": None, "dynatrace": None}
        for backend, wanted in (("elastic", elastic), ("dynatrace", dynatrace)):
            if wanted:
                sinks[backend] = f"{name}-{backend}"
                containers.append(f"{name}-{backend}")
                docker(
                    "run", "-d", "--name", containers[-1], "--network", name,
                    "--network-alias", backend, "--memory", "64m",
                    "-v", f"{ROOT}/tests/sink.py:/sink.py:ro", PYTHON_IMAGE, "python", "/sink.py",
                )  # fmt: skip
        configs = ["collector"] + (["dynatrace"] if dynatrace is not None else [])
        docker(
            "run", "-d", "--name", containers[0], "--network", name, "--memory", "300m",
            "-p", "127.0.0.1::4317", "-p", "127.0.0.1::4318",
            "-p", "127.0.0.1::8889", "-p", "127.0.0.1::13133",
            "-e", "ELASTIC_URL=http://elastic:4318",
            "-e", "ELASTIC_AUTHORIZATION=ApiKey c3ludGhldGlj",
            "-e", "DYNATRACE_OTLP_ENDPOINT=http://dynatrace:4318/api/v2/otlp",
            "-e", "DYNATRACE_AUTHORIZATION=Api-Token synthetic",
            "-v", f"{ROOT}/otel:/otel:ro",
            COLLECTOR_IMAGE, *[f"--config=/otel/{c}.yaml" for c in configs],
        )  # fmt: skip
        ports = {p: published(containers[0], p) for p in (4317, 4318, 8889, 13133)}
        # Docker publishes the ports one by one, so both are waited for.
        wait_for(lambda: httpx.get(f"http://127.0.0.1:{ports[13133]}").is_success)
        wait_for(
            lambda: httpx.post(f"http://127.0.0.1:{ports[4318]}/v1/traces", json={}).is_success
        )
        yield Collector(
            http=f"http://127.0.0.1:{ports[4318]}",
            grpc=f"127.0.0.1:{ports[4317]}",
            metrics=f"http://127.0.0.1:{ports[8889]}/metrics",
            elastic=sinks["elastic"],
            dynatrace=sinks["dynatrace"],
        )
    finally:
        for container in containers:
            subprocess.run(["docker", "rm", "-f", container], capture_output=True)
        subprocess.run(["docker", "network", "rm", name], capture_output=True)


@pytest.fixture
def collector() -> Iterator[Collector]:
    yield from start_collector()


@pytest.fixture
def lonely_collector() -> Iterator[Collector]:
    """A Collector whose backends do not exist."""
    yield from start_collector(elastic=False, dynatrace=False)
