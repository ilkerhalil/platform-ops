"""Digest of one tool call. Gateway, approval store and console must compute the same value."""

from __future__ import annotations

import hashlib
from typing import Any

import rfc8785


def args_digest(tool: str, args: dict[str, Any]) -> str:
    """sha256 over the RFC 8785 (JCS) form of the tool name and its arguments."""
    return "sha256:" + hashlib.sha256(rfc8785.dumps({"args": args, "tool": tool})).hexdigest()
