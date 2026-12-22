"""Run lifecycle. Every status change goes through check_transition."""

from __future__ import annotations

import json
from importlib.resources import files

TRANSITIONS: dict[str, list[str]] = json.loads(
    (files("platform_contracts") / "transitions.json").read_text(encoding="utf-8")
)
TERMINAL = frozenset(status for status, targets in TRANSITIONS.items() if not targets)


class IllegalTransition(ValueError):
    """The run cannot move from its current status to the requested one."""


def check_transition(current: str, target: str) -> None:
    if current not in TRANSITIONS or target not in TRANSITIONS:
        raise IllegalTransition(f"unknown status: {current} -> {target}")
    if target not in TRANSITIONS[current]:
        raise IllegalTransition(f"illegal transition: {current} -> {target}")
