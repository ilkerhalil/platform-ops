# trace-reader (OPS-09)

Reads the trace of one run in three levels, without a model:

1. card: result, duration, cost, number of steps, first error, denials
2. step list: one line per step, suspicious steps marked `!!`
3. content of one step, from the content store (OPS-08)

```sh
export IZ_URL=https://trace-reader.example.internal IZ_TOKEN_FILE=~/.oidc-token
iz goster run_...            # levels 1 and 2
iz goster run_... --adim 5   # level 3
```

| Output | |
|---|---|
| HTTP | `GET /v1/runs/{run_id}/digest`, `GET /v1/runs/{run_id}/steps/{n}`: `{"run_id", "text"}` |
| MCP | streamable HTTP at `/mcp`: `trace_digest(run_id)`, `trace_step(run_id, step)` |
| command line | `iz goster`, a client of the HTTP API |

## Who asks, what they see

Every request carries a corporate OIDC token (same claims and rules as platform-api). The run's
tenant and `trace_id` come from platform-api's `GET /v1/runs/{run_id}`, asked with that token, never
from a span. Another tenant's run is 404. Content is read from OPS-08 with the caller's token
(`content_reader` role); this service holds no content permission. Without the role the digest still
works, but the repeat and empty-result rules have nothing to compare and the card says so.

All returned text is fenced as untrusted data.

## Rules

| Mark | When |
|---|---|
| `hata` | span status error or `error.type`; the run span only when no step explains it |
| `ret` | `platform.policy.decision` is `deny` (the gateway's decision span joins its tool call) |
| `N kez tekrar` | same tool, same arguments, 3 or more times |
| `boş sonuç` | the tool returned nothing, `[]`, `{}` or `""` |
| `alışılmadık süre` | over 30 s, or over 2 s and 5 times the median of 3 or more of the same kind |
| `sonuç kullanılmadı` | a tool succeeded and no model call came after it |

Shortening: identical calls share one line with their count; a result over 2000 characters shows its
head, tail and address; messages the previous model call already had are not shown again.

## Size of the digest

Measured over the 13 recorded synthetic runs (4 to 10 steps) with tiktoken `cl100k_base`
(`uv run --with tiktoken python tests/measure.py`), card and step list together:

| Against | Tokens | Ratio |
|---|---|---|
| the OTLP spans as sent | 3551 / 28173 | 12.6 % |

The raw form holds no content, so the ratio does not count the content that stays in the store.

## Settings

`TRACE_OIDC_ISSUER`, `TRACE_OIDC_AUDIENCE` (platform-api's: the token is forwarded to it),
`TRACE_OIDC_JWKS_URL`, `TRACE_PLATFORM_API_URL`, `TRACE_CONTENT_URL` (optional),
`TRACE_ELASTIC_URL`, `TRACE_ELASTIC_AUTHORIZATION` (the whole header value, e.g. `ApiKey ...`, of a
key with the role `agent-trace-reader`), `TRACE_ELASTIC_INDEX` (default
`traces-agents.otel-default`, the Collector's), `TRACE_ELASTIC_CA_FILE` (internal CA). Port 8405.

Every span of the trace is read, page by page; if a shard does not answer, the reply is 503 rather
than part of a trace.

## Tests

`uv run pytest`. They replay answers recorded from a real Elasticsearch in `tests/recorded/`;
refresh with `tests/recording/record.sh` (real Collector config, the pinned Elasticsearch with
security on, synthetic runs from `tests/scenarios.py`). platform-api and the content store are stubs
that follow their contracts.
