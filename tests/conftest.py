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


def render(env: str, ours: list[str] | None = None, prices: str | None = PRICES) -> str:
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
        "-f", f"/deploy/helm/platform/values-{env}.yaml", *sets,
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


@dataclass
class Collector:
    http: str
    grpc: str
    metrics: str
    sink: str | None

    def send(self, request: ExportTraceServiceRequest) -> None:
        response = httpx.post(
            f"{self.http}/v1/traces",
            content=request.SerializeToString(),
            headers={"Content-Type": "application/x-protobuf"},
            timeout=10,
        )
        response.raise_for_status()

    def requests(self) -> list[dict[str, Any]]:
        """What the Langfuse stand-in received."""
        assert self.sink
        records = [json.loads(line) for line in docker("logs", self.sink).splitlines()]
        return [{**r, "body": base64.b64decode(r["body"])} for r in records]

    def spans(self) -> list[Span]:
        spans: list[Span] = []
        for record in self.requests():
            message = ExportTraceServiceRequest.FromString(record["body"])
            spans += [s for r in message.resource_spans for c in r.scope_spans for s in c.spans]
        return spans

    def wait_spans(self, count: int) -> list[Span]:
        def enough() -> list[Span] | None:
            spans = self.spans()
            return spans if len(spans) >= count else None

        result: list[Span] = wait_for(enough)
        return result


def start_collector(with_sink: bool) -> Iterator[Collector]:
    name = f"platform-ops-test-{uuid.uuid4().hex[:8]}"
    containers = [f"{name}-collector"]
    docker("network", "create", name)
    try:
        if with_sink:
            containers.append(f"{name}-sink")
            docker(
                "run", "-d", "--name", containers[-1], "--network", name,
                "--network-alias", "sink", "--memory", "64m",
                "-v", f"{ROOT}/tests/sink.py:/sink.py:ro", PYTHON_IMAGE, "python", "/sink.py",
            )  # fmt: skip
        docker(
            "run", "-d", "--name", containers[0], "--network", name, "--memory", "300m",
            "-p", "127.0.0.1::4317", "-p", "127.0.0.1::4318",
            "-p", "127.0.0.1::8889", "-p", "127.0.0.1::13133",
            "-e", "LANGFUSE_OTLP_ENDPOINT=http://sink:4318",
            "-e", "LANGFUSE_AUTH_HEADER=Basic c3ludGhldGlj",
            "-v", f"{ROOT}/otel/collector.yaml:/etc/otelcol-contrib/config.yaml:ro",
            COLLECTOR_IMAGE,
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
            sink=containers[1] if with_sink else None,
        )
    finally:
        for container in containers:
            subprocess.run(["docker", "rm", "-f", container], capture_output=True)
        subprocess.run(["docker", "network", "rm", name], capture_output=True)


@pytest.fixture
def collector() -> Iterator[Collector]:
    yield from start_collector(with_sink=True)


@pytest.fixture
def lonely_collector() -> Iterator[Collector]:
    """A Collector whose Langfuse does not exist."""
    yield from start_collector(with_sink=False)
