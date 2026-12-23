"""One JSON file holds the clusters between weeks. The job and a person may write at once."""

import contextlib
import fcntl
import json
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any


def read(folder: Path) -> dict[str, Any]:
    path = folder / "state.json"
    if not path.is_file():
        return {}
    state: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return state


@contextlib.contextmanager
def update(folder: Path) -> Iterator[dict[str, Any]]:
    """Read, change and write back under a lock; nothing is written if the block raises."""
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / "lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        state = read(folder)
        yield state
        temporary = folder / "state.json.tmp"
        temporary.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(temporary, folder / "state.json")
