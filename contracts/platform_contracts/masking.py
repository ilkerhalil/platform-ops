"""Masking patterns shared by the gateway and the trace pipeline.

Checksums decide, not digit counts alone: an 11 digit order number stays readable, a real TCKN,
IBAN or card number does not. Phone numbers have no checksum, so the Turkish mobile format decides.
"""

from __future__ import annotations

import re
from typing import Any

_IBAN = re.compile(r"\bTR\d{2}(?:[ -]?\d){22}\b", re.IGNORECASE)
_CARD = re.compile(r"(?<!\d)\d(?:[ -]?\d){12,18}(?!\d)")
_TCKN = re.compile(r"(?<!\d)[1-9]\d{10}(?!\d)")
_PHONE = re.compile(
    r"(?<!\d)(?:(?:\+|00)?90[ .-]?)?0?\(?5\d{2}\)?[ .-]?\d{3}[ .-]?\d{2}[ .-]?\d{2}(?!\d)"
)
_SECRET_KEY = re.compile(
    r"(^|[_-])(password|passwd|secret|token|cookie|authorization|api[_-]?key|private[_-]?key)$",
    re.IGNORECASE,
)


def _digits(text: str) -> str:
    return re.sub(r"\D", "", text)


def _is_card(digits: str) -> bool:
    total = 0
    for index, char in enumerate(reversed(digits)):
        value = int(char)
        if index % 2:
            value = value * 2 - 9 if value > 4 else value * 2
        total += value
    return total % 10 == 0


def _is_tckn(digits: str) -> bool:
    d = [int(c) for c in digits]
    tenth = (sum(d[0:9:2]) * 7 - sum(d[1:8:2])) % 10
    return d[9] == tenth and d[10] == sum(d[:10]) % 10


def mask_text(text: str) -> str:
    text = _IBAN.sub("[IBAN]", text)

    def card(match: re.Match[str]) -> str:
        digits = _digits(match.group())
        return f"[CARD *{digits[-4:]}]" if _is_card(digits) else match.group()

    text = _CARD.sub(card, text)
    text = _TCKN.sub(lambda m: "[TCKN]" if _is_tckn(m.group()) else m.group(), text)
    return _PHONE.sub("[PHONE]", text)


def mask_value(value: Any, key: str = "") -> Any:
    """Mask strings recursively. Values under secret-looking keys are dropped entirely."""
    if key and _SECRET_KEY.search(key):
        return "[REDACTED]"
    if isinstance(value, str):
        return mask_text(value)
    if isinstance(value, dict):
        return {k: mask_value(v, str(k)) for k, v in value.items()}
    if isinstance(value, list):
        return [mask_value(v) for v in value]
    if isinstance(value, int) and not isinstance(value, bool):
        masked = mask_text(str(value))
        return value if masked == str(value) else masked
    return value
