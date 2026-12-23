"""Settings, read from BUNDLER_* environment variables."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    docket_url: str
    docket_key: str  # role `security`, tenants `*`
    database_url: str
    store: str  # directory, or http(s) server that accepts GET and PUT
    signing_key: Path  # ES256 private key, PEM
    webhook_secret: str
    envs: tuple[str, ...]
    interval_seconds: float
    refresh_seconds: float  # rules are fetched again even without a visible change
    opa: str
    port: int

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> Settings:
        return cls(
            docket_url=env["BUNDLER_DOCKET_URL"],
            docket_key=Path(env["BUNDLER_DOCKET_KEY_FILE"]).read_text().strip(),
            database_url=env["BUNDLER_DATABASE_URL"],
            store=env["BUNDLER_STORE"],
            signing_key=Path(env["BUNDLER_SIGNING_KEY_FILE"]),
            webhook_secret=Path(env["BUNDLER_WEBHOOK_SECRET_FILE"]).read_text().strip(),
            envs=tuple(env.get("BUNDLER_ENVS", "pilot").split(",")),
            interval_seconds=float(env.get("BUNDLER_INTERVAL_SECONDS", "30")),
            refresh_seconds=float(env.get("BUNDLER_REFRESH_SECONDS", "600")),
            opa=env.get("BUNDLER_OPA", "opa"),
            port=int(env.get("BUNDLER_PORT", "8406")),
        )
