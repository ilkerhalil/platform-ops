"""Load the JSON Schemas and validate instances against them."""

from __future__ import annotations

import json
from functools import lru_cache
from importlib.resources import files
from typing import Any

from jsonschema import Draft202012Validator, FormatChecker

_ROOT = files("platform_contracts") / "schemas"
_SUFFIX = ".schema.json"


class ContractError(ValueError):
    """The instance does not match the contract."""


def schema_names() -> list[str]:
    return sorted(p.name.removesuffix(_SUFFIX) for p in _ROOT.iterdir() if p.name.endswith(_SUFFIX))


@lru_cache
def load_schema(name: str) -> dict[str, Any]:
    if name not in schema_names():
        raise KeyError(f"unknown contract: {name}")
    schema: dict[str, Any] = json.loads((_ROOT / f"{name}{_SUFFIX}").read_text(encoding="utf-8"))
    return schema


def validate(name: str, instance: Any) -> None:
    validator = Draft202012Validator(load_schema(name), format_checker=FormatChecker())
    errors = sorted(validator.iter_errors(instance), key=lambda e: list(map(str, e.path)))
    if errors:
        lines = ["/".join(map(str, e.path)) + ": " + e.message for e in errors]
        raise ContractError(f"{name}: " + "; ".join(lines))
