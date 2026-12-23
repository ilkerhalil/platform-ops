"""One round: read what is published, and if it changed, publish a new bundle."""

from __future__ import annotations

import hashlib
import logging
import time
from datetime import UTC, datetime

from . import bundle, history
from .config import Settings
from .docket_source import Docket, Published
from .store import Store

log = logging.getLogger("policy_bundler")


class Publisher:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._docket = Docket(settings.docket_url, settings.docket_key)
        self._store = Store(settings.store)
        self._seen: list[Published] | None = None
        self._tools: bundle.ToolHashes | None = None
        self._fetched = 0.0
        self.ok = False
        self.last_success = 0.0

    def run(self, cause: str, event_at: datetime | None = None) -> bool:
        """True when a new bundle reached the store. A failure leaves the old one in place."""
        try:
            with history.connect(self._settings.database_url) as conn:
                history.init(conn)
                conn.execute("SELECT pg_advisory_lock(%s)", (history.LOCK,))
                published = self._publish(conn, cause, event_at)
        except Exception:
            self.ok, self._seen = False, None
            log.exception("policy bundle not published (%s); the old bundle stays active", cause)
            return False
        self.ok, self.last_success = True, time.time()
        return published

    def _publish(self, conn: history.Connection, cause: str, event_at: datetime | None) -> bool:
        published = self._docket.published(self._settings.envs)
        # Read every round: an approval changes no deployment.
        tools = self._docket.tool_hashes(sorted({p.tenant for p in published}))
        last = history.latest(conn)
        current = self._store.get()
        in_place = bool(
            last and current and hashlib.sha256(current).hexdigest() == last["bundle_sha256"]
        )
        stale = time.monotonic() - self._fetched >= self._settings.refresh_seconds
        unchanged = published == self._seen and tools == self._tools
        if cause == "timer" and in_place and unchanged and not stale:
            return False
        rules = self._docket.rules(published)
        fetched = time.monotonic()
        if in_place and last and bundle.revision(rules, tools) == last["revision"]:
            self._seen, self._tools, self._fetched = published, tools, fetched
            return False
        rev, data = bundle.build(rules, self._settings.signing_key, self._settings.opa, tools)
        seconds = (datetime.now(UTC) - event_at).total_seconds() if event_at else None
        with conn.transaction():
            # The store is written last inside the transaction: no bundle without its record.
            history.record(conn, rules, rev, hashlib.sha256(data).hexdigest(), cause, seconds)
            self._store.put(data)
        self._seen, self._tools, self._fetched = published, tools, fetched
        log.info("published %s with %d rules (%s, %s s)", rev, len(rules), cause, seconds)
        return True

    def close(self) -> None:
        self._docket.close()
