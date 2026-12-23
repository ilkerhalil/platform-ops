"""Steps of a run and the rules that make one suspicious. No model, no I/O."""

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from statistics import median
from typing import Any

from trace_reader.source import Span

REPEATS = 3
SLOW_SECONDS = 30.0
SLOW_FACTOR = 5.0
SLOW_FLOOR_SECONDS = 2.0


@dataclass
class Step:
    number: int
    operation: str
    name: str
    span: Span
    failed: bool
    decision: str
    rule: str
    error_type: str
    arguments: str | None = None  # canonical JSON, when the content was read
    empty: bool = False
    flags: list[str] = field(default_factory=list)

    @property
    def seconds(self) -> float:
        return (self.span.end - self.span.start).total_seconds()

    @property
    def denied(self) -> bool:
        return self.decision == "deny"


def _covers(outer: Span, inner: Span) -> bool:
    return outer.start <= inner.start and inner.end <= outer.end


def _step(span: Span) -> Step:
    attributes = span.attributes
    operation = str(attributes["gen_ai.operation.name"])
    key = {"invoke_agent": "gen_ai.agent.name", "chat": "gen_ai.request.model"}.get(
        operation, "gen_ai.tool.name"
    )
    error_type = str(attributes.get("error.type", ""))
    return Step(
        number=0,
        operation=operation,
        name=str(attributes.get(key, "?")),
        span=span,
        failed=span.failed or bool(error_type),
        decision=str(attributes.get("platform.policy.decision", "")),
        rule=str(attributes.get("platform.policy.rule", "")),
        error_type=error_type,
    )


def build_steps(spans: list[Span], run_id: str, tenant: str) -> list[Step]:
    """The run's own spans as numbered steps; a policy decision joins its tool call."""
    own = [
        s
        for s in spans
        if s.attributes.get("gen_ai.operation.name")
        and s.attributes.get("platform.run.id") == run_id
        and s.attributes.get("platform.tenant", tenant) == tenant
    ]
    steps = [_step(s) for s in sorted(own, key=lambda s: (s.start, s.end))]
    merged: set[str] = set()
    for decision in [s for s in steps if s.span.service == "policy-service"]:
        for call in steps:
            if (
                call.span.service != "policy-service"
                and call.name == decision.name
                and call.operation == decision.operation
                and _covers(call.span, decision.span)
            ):
                if decision.decision != "allow":
                    call.decision, call.rule = decision.decision, decision.rule
                merged.add(decision.span.span_id)
                break
    steps = [s for s in steps if s.span.span_id not in merged]
    for number, step in enumerate(steps, 1):
        step.number = number
    return steps


def set_content(step: Step, arguments: list[Any] | None, result: list[Any] | None) -> None:
    if arguments is not None:
        step.arguments = json.dumps(arguments, sort_keys=True, ensure_ascii=False)
    if result is not None:
        step.empty = all(item in (None, "", [], {}) for item in result)


def mark(steps: list[Step]) -> None:
    calls = [s for s in steps if s.operation == "execute_tool"]
    last_chat = max((s.span.start for s in steps if s.operation == "chat"), default=None)
    for step in steps:
        root = step.operation == "invoke_agent"
        # The run span repeats its children's failure; only its own failure is marked.
        repeated = root and any(
            (s.failed or s.denied) and s.operation != "invoke_agent" for s in steps
        )
        if step.failed and not step.denied and not repeated:
            step.flags.append("hata " + step.error_type if step.error_type else "hata")
        if step.denied:
            step.flags.append(f"ret kural {step.rule}" if step.rule else "ret")
        if root:
            continue
        if step.arguments is not None:
            same = sum(c.name == step.name and c.arguments == step.arguments for c in calls)
            if same >= REPEATS:
                step.flags.append(f"{same} kez tekrar")
        if step.empty and not step.failed and not step.denied:
            step.flags.append("boş sonuç")
        peers = [s.seconds for s in steps if (s.operation, s.name) == (step.operation, step.name)]
        unusual = (
            len(peers) >= REPEATS
            and step.seconds > SLOW_FLOOR_SECONDS
            and step.seconds > SLOW_FACTOR * median(peers)
        )
        if step.seconds > SLOW_SECONDS or unusual:
            step.flags.append("alışılmadık süre")
        if (
            step.operation == "execute_tool"
            and not step.failed
            and step.decision in ("", "allow")
            and (last_chat is None or last_chat < step.span.end)
        ):
            step.flags.append("sonuç kullanılmadı")


def grouped(steps: list[Step]) -> list[list[Step]]:
    """Calls of one tool with the same input and outcome share a line, at the first call."""
    groups: dict[object, list[Step]] = {}
    for step in steps:
        key: object = step.number
        if step.operation == "execute_tool" and step.arguments is not None:
            key = (step.name, step.arguments, step.failed, step.decision, step.empty)
        groups.setdefault(key, []).append(step)
    return list(groups.values())


def cache_read(attributes: Mapping[str, Any]) -> str:
    cached = attributes.get("gen_ai.usage.cache_read.input_tokens")
    return f" (önbellek {cached})" if cached else ""
