"""Run tokens of boxes and OIDC tokens of readers."""

from __future__ import annotations

from typing import Any

import jwt
from platform_contracts import validate

from .config import Settings

READER_ROLE = "content_reader"


class Invalid(Exception):
    pass


class Tokens:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._run = jwt.PyJWKClient(settings.run_jwks_url, cache_keys=True, lifespan=300)
        self._oidc = jwt.PyJWKClient(settings.oidc_jwks_url, cache_keys=True, lifespan=300)

    def _decode(
        self, client: jwt.PyJWKClient, token: str, algorithms: list[str], **expected: str
    ) -> dict[str, Any]:
        try:
            key = client.get_signing_key_from_jwt(token)
            claims: dict[str, Any] = jwt.decode(
                token,
                key.key,
                algorithms=algorithms,
                options={"require": ["exp", "iss", "aud", "sub"]},
                **expected,  # type: ignore[arg-type]
            )
        except jwt.PyJWTError as exc:
            raise Invalid from exc
        return claims

    def run(self, token: str) -> dict[str, Any]:
        claims = self._decode(
            self._run, token, ["ES256"], issuer="platform-api", audience="agent-gateway"
        )
        try:
            validate("run-token", claims)
        except Exception as exc:
            raise Invalid from exc
        return claims

    def reader(self, token: str) -> dict[str, Any]:
        claims = self._decode(
            self._oidc,
            token,
            ["RS256", "ES256"],
            issuer=self._settings.oidc_issuer,
            audience=self._settings.oidc_audience,
        )
        if not isinstance(claims.get("tenant"), str) or not isinstance(claims.get("roles"), list):
            raise Invalid
        return claims
