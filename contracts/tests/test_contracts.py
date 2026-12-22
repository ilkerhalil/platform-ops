from __future__ import annotations

import json
from pathlib import Path

import pytest

from platform_contracts import (
    ContractError,
    IllegalTransition,
    TraceContractError,
    args_digest,
    check_transition,
    load_schema,
    mask_text,
    mask_value,
    models,
    schema_names,
    validate,
    validate_span,
)
from platform_contracts.trace import TRACE_CONTRACT
from platform_contracts.transitions import TERMINAL, TRANSITIONS

EXAMPLES = Path(__file__).parents[1] / "platform_contracts" / "examples"


@pytest.mark.parametrize("name", schema_names())
def test_every_schema_has_a_valid_example_and_a_model(name: str) -> None:
    instance = json.loads((EXAMPLES / "valid" / f"{name}.json").read_text(encoding="utf-8"))
    validate(name, instance)
    getattr(models, load_schema(name)["title"]).model_validate(instance)


INVALID = sorted((EXAMPLES / "invalid").glob("*.json"))


@pytest.mark.parametrize("path", INVALID, ids=lambda p: p.stem)
def test_invalid_examples_are_rejected(path: Path) -> None:
    with pytest.raises(ContractError):
        validate(path.name.split(".")[0], json.loads(path.read_text(encoding="utf-8")))


def test_field_names_are_pinned() -> None:
    """Renaming a field must break a test here before it breaks a service."""
    assert set(load_schema("policy-context")["required"]) == {
        "tainted", "batch_records", "pilot_group", "approval_ids",
    }
    assert set(load_schema("run-token")["properties"]) == {
        "iss", "aud", "sub", "subject_type", "tenant", "agent", "version", "env", "run_id",
        "chain", "pilot_group", "scope_ceiling", "iat", "exp", "jti",
    }
    assert set(load_schema("run")["properties"]["status"]["enum"]) == set(TRANSITIONS)


def test_transitions() -> None:
    check_transition("queued", "running")
    for current, target in [("completed", "running"), ("queued", "completed"), ("queued", "x")]:
        with pytest.raises(IllegalTransition):
            check_transition(current, target)
    assert {"completed", "failed", "cancelled", "frozen", "rejected", "handed_off"} == TERMINAL


def test_args_digest_ignores_key_order_but_not_values() -> None:
    assert args_digest("a.b", {"x": 1, "y": "ş"}) == args_digest("a.b", {"y": "ş", "x": 1})
    assert args_digest("a.b", {"x": 100}) != args_digest("a.b", {"x": 10000})
    assert args_digest("a.b", {}) != args_digest("a.c", {})


def test_masking() -> None:
    text = "TCKN 10000000146, IBAN TR33 0006 1005 1978 6457 8413 26, kart 4111 1111 1111 1111"
    assert mask_text(text) == "TCKN [TCKN], IBAN [IBAN], kart [CARD *1111]"
    assert mask_text("ara: 0555 000 00 00") == "ara: [PHONE]"
    assert mask_text("TR330006100519786457841326") == "[IBAN]"
    assert mask_text("sipariş 12345678901, 12.450 TL") == "sipariş 12345678901, 12.450 TL"
    raw = {"api_key": "x", "n": 10000000146, "l": ["4111111111111111"], "ok": True}
    masked = {"api_key": "[REDACTED]", "n": "[TCKN]", "l": ["[CARD *1111]"], "ok": True}
    assert mask_value(raw) == masked
    assert mask_value({"gen_ai.usage.input_tokens": 5}) == {"gen_ai.usage.input_tokens": 5}


def test_trace_contract() -> None:
    span = dict.fromkeys(TRACE_CONTRACT["operations"]["chat"], "x")
    span["gen_ai.operation.name"] = "chat"
    validate_span(span)
    with pytest.raises(TraceContractError, match="platform.run.id"):
        validate_span({k: v for k, v in span.items() if k != "platform.run.id"})
    with pytest.raises(TraceContractError, match="content"):
        validate_span({**span, "gen_ai.input.messages": "metin"})
    with pytest.raises(TraceContractError):
        validate_span({"gen_ai.operation.name": "model.complete"})
