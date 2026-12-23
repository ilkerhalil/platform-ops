"""Corporate OIDC tokens, with platform-api's claim rules (CONTRACTS.md)."""

import asyncio
from dataclasses import dataclass

import jwt

from trace_reader.errors import ReaderError

# content_reader is the content store's role; the store checks it.
ROLES = frozenset(
    {"viewer", "developer", "approver", "security", "expert", "content_reader", "service"}
)


@dataclass(frozen=True)
class Principal:
    tenant: str
    roles: frozenset[str]
    token: str


class OidcVerifier:
    def __init__(self, issuer: str, audience: str, jwks_url: str) -> None:
        self._issuer, self._audience = issuer, audience
        self._jwks = jwt.PyJWKClient(jwks_url, cache_keys=True, lifespan=300)

    async def verify(self, authorization: str) -> Principal:
        scheme, _, token = authorization.partition(" ")
        if scheme.lower() != "bearer" or not token:
            raise ReaderError(401, "invalid_token", "Bearer token gerekli.")
        try:
            key = await asyncio.to_thread(self._jwks.get_signing_key_from_jwt, token)
            claims = jwt.decode(
                token,
                key.key,
                algorithms=["RS256", "ES256"],
                audience=self._audience,
                issuer=self._issuer,
                options={"require": ["exp", "iss", "aud", "sub"]},
            )
        except jwt.PyJWKClientConnectionError as exc:
            raise ReaderError(503, "identity_provider_unavailable", "JWKS alınamıyor.") from exc
        except jwt.PyJWTError as exc:
            raise ReaderError(401, "invalid_token", "Token geçersiz.") from exc
        tenant, roles = claims.get("tenant"), claims.get("roles")
        if not isinstance(tenant, str) or not tenant or not isinstance(roles, list):
            raise ReaderError(401, "invalid_token", "tenant ve roles alanları gerekli.")
        known = ROLES & {str(role) for role in roles}
        if not known:
            raise ReaderError(403, "forbidden", "Token platform rolü taşımıyor.")
        return Principal(tenant=tenant, roles=frozenset(known), token=token)
