"""Writes the content of one step of the own run through the gateway."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Literal

import httpx

Part = Literal["input", "tools", "output", "arguments", "result"]


class ContentClient:
    def __init__(self, gateway_url: str, run_id: str, run_token: str) -> None:
        self._run_id = run_id
        self._http = httpx.Client(
            base_url=f"{gateway_url.rstrip('/')}/content",
            headers={"Authorization": f"Bearer {run_token}"},
            timeout=30,
        )

    def put(self, step_id: str, part: Part, items: Sequence[Any], name: str) -> str:
        """Returns the address for the span's ``*_ref`` attribute.

        ``items`` is the whole ordered input of a model call, not only what is new: the service
        stores each item once. ``name`` is the model or the tool. Raises ``httpx.HTTPError``.
        """
        response = self._http.put(
            f"/v1/runs/{self._run_id}/steps/{step_id}/{part}",
            json={"items": list(items), "name": name},
        )
        response.raise_for_status()
        ref: str = response.json()["ref"]
        return ref

    def close(self) -> None:
        self._http.close()
