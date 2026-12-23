"""Settings, read from CONTENT_* environment variables."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    database_url: str
    s3_endpoint: str
    s3_bucket: str
    s3_access_key: str
    s3_secret_key: str
    keys_dir: Path  # <key id>.key, 32 random bytes each, from the vault
    active_key: str
    run_jwks_url: str  # platform-api, for run tokens
    oidc_jwks_url: str  # corporate identity provider, for readers
    oidc_issuer: str
    oidc_audience: str
    port: int = 8404

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> Settings:
        def secret(name: str) -> str:
            return Path(env[name]).read_text().strip()

        return cls(
            database_url=env["CONTENT_DATABASE_URL"],
            s3_endpoint=env["CONTENT_S3_ENDPOINT"],
            s3_bucket=env["CONTENT_S3_BUCKET"],
            s3_access_key=secret("CONTENT_S3_ACCESS_KEY_FILE"),
            s3_secret_key=secret("CONTENT_S3_SECRET_KEY_FILE"),
            keys_dir=Path(env["CONTENT_KEYS_DIR"]),
            active_key=env["CONTENT_ACTIVE_KEY"],
            run_jwks_url=env["CONTENT_RUN_JWKS_URL"],
            oidc_jwks_url=env["CONTENT_OIDC_JWKS_URL"],
            oidc_issuer=env["CONTENT_OIDC_ISSUER"],
            oidc_audience=env["CONTENT_OIDC_AUDIENCE"],
            port=int(env.get("CONTENT_PORT", "8404")),
        )
