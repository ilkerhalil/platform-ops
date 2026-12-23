"""Where OPA pulls from: a directory, or an HTTP server that accepts GET and PUT."""

from __future__ import annotations

import os
from pathlib import Path

import httpx

KEY = "policy/bundle.tar.gz"


class Store:
    def __init__(self, location: str) -> None:
        self._url = location.rstrip("/") if location.startswith(("http://", "https://")) else None
        self._path = Path(location) / KEY

    def get(self) -> bytes | None:
        if self._url is None:
            return self._path.read_bytes() if self._path.is_file() else None
        response = httpx.get(f"{self._url}/{KEY}", timeout=20)
        if response.status_code == 404:
            return None
        response.raise_for_status()
        return response.content

    def put(self, data: bytes) -> None:
        if self._url is not None:
            httpx.put(f"{self._url}/{KEY}", content=data, timeout=60).raise_for_status()
            return
        self._path.parent.mkdir(parents=True, exist_ok=True)
        partial = self._path.with_suffix(f".{os.getpid()}.partial")
        partial.write_bytes(data)
        partial.replace(self._path)
