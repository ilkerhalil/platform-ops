"""Trace contract: required attributes per operation, and content that must never be in a span."""

from __future__ import annotations

import json
from collections.abc import Mapping
from importlib.resources import files
from typing import Any

TRACE_CONTRACT: dict[str, Any] = json.loads(
    (files("platform_contracts") / "trace.json").read_text(encoding="utf-8")
)


class TraceContractError(ValueError):
    """The span breaks the trace contract."""


def validate_span(attributes: Mapping[str, Any]) -> None:
    operation = attributes.get("gen_ai.operation.name")
    required = TRACE_CONTRACT["operations"].get(operation)
    if required is None:
        raise TraceContractError(f"unknown gen_ai.operation.name: {operation!r}")
    missing = [key for key in required if attributes.get(key) is None]
    if missing:
        raise TraceContractError(f"{operation}: missing {', '.join(missing)}")
    content = [key for key in TRACE_CONTRACT["forbidden"] if key in attributes]
    if content:
        raise TraceContractError(f"{operation}: content is not allowed in {', '.join(content)}")
