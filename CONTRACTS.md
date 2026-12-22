# Platform contracts

The task list ("Yapılacak işler") decides what is built. This file and `contracts/` decide how the
repos fit together. Change either only through a PR to this repo.

`contracts/` is an installable package, `platform-contracts` (Python) and `contracts/typescript`:
JSON Schemas, generated types, `args_digest`, `check_transition`, `validate_span`, `mask_value`.
Do not copy any of these into another repo.

## Path of one run

```
caller -> platform-api -> (Procrastinate) worker -> runtime-controller -> box
box -> agentgateway -> /mcp        tools        (run_token + x-agent-grant, policy-service decides)
                    -> /registry   docket       (gateway adds the docket key)
                    -> /platform   platform-api (run_token)
                    -> /packages   package store
box -> LiteLLM -> vLLM                          (per-run key)
box, gateway, LiteLLM, platform-api -> OTel Collector -> Langfuse
```

The box may reach only agentgateway, LiteLLM, the Collector and DNS.

| Service | Repo | Port |
|---|---|---|
| platform-api (and worker) | platform-api | 8401 |
| policy-service | agent-gateway | 8402 |
| runtime-controller | agent-runtime | 8403 |
| agentgateway | agent-gateway | 8410 |
| LiteLLM | agent-gateway | 4000 |
| mock MCP server | agent-catalog | 8420 |
| docket registry | agent-registry | 8100 |
| OTel Collector | platform-ops | 4317, 4318 |

## Errors

Every non-2xx body is `{"error": {"code", "message", "status", "rule"?, "run_id"?, "details"?}}`.

| Status | Meaning |
|---|---|
| 401 | No token, or the token is invalid, expired or belongs to a finished run |
| 403 | Not allowed: tool, scope, caller, policy, or `approval_required` |
| 404 | Not found, or it belongs to another tenant |
| 409 | Same `Idempotency-Key` with different content, or an illegal status change |
| 423 | Agent is frozen |
| 503 | Freeze state, run state or policy is unknown. Always deny, never guess |

## platform-api

Callers authenticate with corporate OIDC tokens. Claims used: `sub`, `tenant`, `roles`
(`viewer`, `developer`, `approver`, `security`, `service`), `client_id` for services, `groups`.
`pilot_group` in a request must be one of the caller's `groups`.

| Endpoint | Caller | Notes |
|---|---|---|
| `POST /v1/agents/{tenant}/{agent}/runs?wait=20` | user, service | `Idempotency-Key` required. Body `{"input": object, "env": "pilot", "pilot_group": null}`. 202 `Run` |
| `GET /v1/runs`, `GET /v1/runs/{run_id}` | user, service | `Run` |
| `POST /v1/runs/{run_id}:cancel` | user, service | |
| `GET /v1/runs/{run_id}/events` | user, service | SSE. `id:` is `seq`, supports `Last-Event-ID` |
| `POST /v1/runs/{run_id}/events` | box | Body `{"events": [{"type", "ts", "data"}]}`. The server assigns `seq` |
| `GET /v1/runs/{run_id}/input` | box | `{"input": object}` |
| `POST /v1/runs/{run_id}/result` | box | `{"status", "result", "error", "cost_usd"}`, status is `completed`, `handed_off`, `cancelled`, `frozen` or `failed` |
| `GET /v1/runs/{run_id}/active` | policy-service (OIDC token, role `service`) | `{"active": bool}`. False once the run is terminal |
| `GET /.well-known/jwks.json` | anyone | Old and new key together during rotation |
| `GET /v1/agents...`, `:freeze`, `:request-unfreeze`, `:unfreeze`, `GET /v1/decisions` | user | docket bridge, status codes unchanged |

Box calls carry the run_token; `run_id` in the path must equal the claim.
Statuses and allowed changes: `platform_contracts/transitions.json`.

## run_token and grant

- run_token: ES256 JWT, claims in `run-token.schema.json`, `kid` in the header. Says who, which
  agent and which run. Never logged, never put in a span.
- grant: signed by docket (Ed25519), sent as `x-agent-grant`. Says which tools and scopes.
- The gateway requires both. Tenant, agent, version and env must be equal in the two.
- `sub` is a pseudonym. docket receives the same value as `subject`, with the same `subject_type`.

## agentgateway

Paths open to a box: `/mcp`; on `/registry` its own `GET .../resolve` and `POST .../attest` and
`GET /v1/revocations`; on `/platform` the box endpoints of its own run; on `/packages` its own
package. The gateway adds `x-run-id` for the tool server and removes run_token and grant.

## policy-service

`POST /check` on every `tools/call`: body `{"tool", "arguments"}`, headers `Authorization: Bearer
<run_token>` and `x-agent-grant`. The order is fixed: token and grant valid and for the same
agent, run active, agent not frozen, tool in grant, scopes sufficient, then policy rules.
Tool metadata comes from `agent-catalog/tools/*.yaml`; a tool without a file is closed. Nothing
that grants permission is ever read from the request body. The decision goes to the span as
`platform.policy.decision` (`allow`, `deny`, `approval_required`) and `platform.policy.rule`.
A `write` tool is refused with 403 `approval_required` (rule 2) without a matching approval.

## runtime-controller

`POST /v1/boxes` (`BoxRequest` -> `Box`, 201, or 200 when the run_id already has a box),
`GET /v1/boxes/{run_id}`, `DELETE /v1/boxes/{run_id}`. Bearer service token.
`DELETE` answers 204, or 404 when there is no box.
The controller creates the per-run LiteLLM key and deletes it when the box ends. The key carries
`team_id` (the agent's `owner`) and `metadata` `tenant`, `agent`, `run_id`, which the freeze hook reads.
Services run in the namespace `platform`, boxes in `agent-runs`; NetworkPolicies select
`app.kubernetes.io/name`.

Box environment: `RUN_ID`, `RUN_TOKEN`, `LLM_KEY`, `TRACEPARENT`, `PACKAGE_REF`, `PACKAGE_DIGEST`,
`TENANT`, `AGENT`, `AGENT_VERSION`, `RUN_ENV`, `MAX_SECONDS`, `MAX_STEPS`, `BUDGET_USD`,
`GATEWAY_URL`, `LLM_BASE_URL`, `REGISTRY_PUBLIC_KEY` (docket's JWKS), `MODEL_PRICES`,
`OTEL_EXPORTER_OTLP_ENDPOINT`.
The box sends the event `message_delta {"name": "heartbeat"}` every 20 seconds.

## Packages

`agents/<name>/agent.yaml` (`agent-package.schema.json`), `prompt.md`, `skills/<name>/SKILL.md`,
`agent.py` when `type: code`. Evals live in `evals/<name>/` and are not part of the package.

`package_digest`: for every file outside `__pycache__`, POSIX path relative to the package root and `sha256` hex of its
bytes; sort by path; `sha256` of the UTF-8 text made of `<path>\0<hex>\n` lines; prefix `sha256:`.
Timestamps and modes never count. The package is stored as `packages/<digest hex>.tar.gz` and that
is also the `package_ref`, so a digest is enough to find a package. The archive is reproducible:
sorted entries, zero mtime, uid and gid, mode 0644, no symlinks. The store is a directory or an HTTP
server that answers `GET` and `PUT` on the same keys. The box verifies the digest after unpacking.

| agent.yaml | docket AgentManifest |
|---|---|
| `agent`, `version`, `owner`, `tenant`, `purpose`, `tools`, `skills`, `data_scopes`, `human_gate`, `allowed_callers`, `pilot_groups` | same name |
| `model`, `budget_usd_per_run` | `model_policy.primary`, `model_policy.budget_usd_per_task` |
| `evals.*` | `evals.*` |
| `fallback` | `sla.fallback` |
| computed | `package_digest` |

## Trace

OpenTelemetry GenAI, version pinned in `platform_contracts/trace.json`, which also lists required,
optional and forbidden attributes. Content is never written to a span, only `*_ref` addresses.
platform-api starts the trace; the box receives `TRACEPARENT` and sends `traceparent` on every
model and tool call.
