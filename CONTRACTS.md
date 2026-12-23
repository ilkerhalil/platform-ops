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
                    -> /content    content store (run_token, write only)
box -> LiteLLM -> vLLM                          (per-run key)
box, gateway, LiteLLM, platform-api -> OTel Collector -> Elasticsearch (traces) <- trace-reader
                                                   \-> Dynatrace (health data, if set)
```

The box may reach only agentgateway, LiteLLM, the Collector and DNS.

| Service | Repo | Port |
|---|---|---|
| platform-api (and worker) | platform-api | 8401 |
| policy-service | agent-gateway | 8402 |
| runtime-controller | agent-runtime | 8403 |
| agentgateway | agent-gateway | 8410 |
| agentgateway, tool lists for policy-service only, never for boxes | agent-gateway | 8411 |
| trace-reader | platform-ops | 8405 |
| LiteLLM | agent-gateway | 4000 |
| content store | platform-ops | 8404 |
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
| 422 | platform-api: the input does not fit the manifest's `input_schema` (`invalid_input`) |
| 423 | Frozen. `agent_frozen` ends the run; `tool_frozen` and `writes_frozen` close only that call |
| 429 | Too many calls of one tool by one run (`rate_limited`); `Retry-After` in seconds |
| 503 | Freeze state, run state or policy is unknown. Always deny, never guess |

## platform-api

Callers authenticate with corporate OIDC tokens. Claims used: `sub`, `tenant`, `roles`
(`viewer`, `developer`, `approver`, `security`, `expert`, `content_reader`, `service`), `client_id` for services, `groups`.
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
An allowed call gets `x-tool-timeout`, the `timeout_seconds` of the tool (30 when unset, 300 at
most). The gateway passes it on and every server behind it, `TOOLS_MCP_URL` included, must enforce it.
Freezes come from `GET /v1/revocations?scopes=all`, whose rows add `scope_type` (`agent`, `tool`,
`model`, `write`) and `scope_value`. A write freeze closes `/check/git` too.

## runtime-controller

`POST /v1/boxes` (`BoxRequest` -> `Box`, 201, or 200 when the run_id already has a box),
`GET /v1/boxes/{run_id}`, `DELETE /v1/boxes/{run_id}`. Bearer service token.
`DELETE` answers 204, or 404 when there is no box.
The controller creates the per-run LiteLLM key and deletes it when the box ends. The key carries
`team_id` (the agent's `owner`) and `metadata` `tenant`, `agent`, `run_id`, which the freeze hook reads.
Services run in the namespace `platform`, boxes in `agent-runs`; NetworkPolicies select
`app.kubernetes.io/name`.

Box environment: `RUN_ID`, `RUN_TOKEN`, `LLM_KEY`, `TRACEPARENT`, `PACKAGE_REF`, `PACKAGE_DIGEST`,
`TENANT`, `AGENT`, `AGENT_VERSION`, `RUN_ENV`, `ATTEMPT`, `MAX_SECONDS`, `MAX_STEPS`, `BUDGET_USD`,
`TOOL_SEARCH_OVER` (optional: above this many tools an md agent searches for them),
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
| `input_schema` | `input_schema`, checked by platform-api before a run is queued |
| `limits.max_seconds`, `limits.max_steps` | `limits`; they only lower the platform's limits |

## Trace

OpenTelemetry GenAI, version pinned in `platform_contracts/trace.json`, which also lists required,
optional and forbidden attributes. Content is never written to a span, only `*_ref` addresses.
platform-api starts the trace; the box receives `TRACEPARENT` and sends `traceparent` on every
model and tool call.

## Approval and pause

A write needs a person. One approval covers one call: this run, this tool, exactly these arguments.

1. The box calls the tool. policy-service answers 403 `approval_required` with
   `details: {"tool", "args_digest"}`.
2. The box saves its checkpoint and calls `:suspend`, then exits. In one transaction platform-api
   creates the approvals, computes `args_digest` and the summary itself (from the tool's
   `summary_template`) and moves the run to `waiting_approval`. The run_token stops working.
3. A person decides. The person who started the run cannot decide.
4. The run is queued again with the same version, a new run_token, `attempt + 1` and what is left of
   time and budget. A denial also continues the run: the agent receives the reason as the tool result.
   An approval that expires ends the run as `rejected`. Freeze or cancel ends it as usual.
5. The new box asks docket for a new grant, loads the checkpoint and repeats the call.
   policy-service spends the approval with `approvals:use` as the last check. Of two calls at the
   same time one loses. An approval is spent even when the tool then fails.

| Endpoint | Caller | Notes |
|---|---|---|
| `POST /v1/runs/{run_id}:suspend` | box | `{"approvals": [{"tool", "arguments", "tool_call_id"}], "cost_usd"}`, 200 `{"approvals": [Approval]}` |
| `GET /v1/runs/{run_id}/input` | box | adds `"resume": null` or `{"decisions": [{"approval_id", "tool_call_id", "tool", "args_digest", "status", "reason"}]}` |
| `PUT /v1/runs/{run_id}/checkpoints/{checkpoint_id}?ns=` | box | `{"parent_id", "checkpoint": {"type", "data"}, "metadata": {"type", "data"}}`, `data` is base64. 4 MB at most |
| `PUT /v1/runs/{run_id}/checkpoints/{checkpoint_id}/writes/{task_id}?ns=` | box | `{"task_path", "writes": [{"idx", "channel", "type", "data"}]}` |
| `GET /v1/runs/{run_id}/checkpoints?ns=&checkpoint_id=` | box | newest, or the one asked for, with its `writes`. 404 when there is none |
| `GET /v1/approvals?status=`, `GET /v1/approvals/{approval_id}` | user | The single one adds `arguments`. Roles `approver`, `security`, own tenant |
| `POST /v1/approvals/{approval_id}:decide` | user, role `approver` | `{"decision": "approve" or "deny", "reason"}`, reason required for deny. 409 when already decided |
| `POST /v1/runs/{run_id}/approvals:use` | policy-service | `{"tool", "args_digest"}`, 200 `{"approval_id"}`, 409 when none is approved, unused and in time |
| `POST /v1/runs/{run_id}:taint` | policy-service | 204. Never cleared |

Checkpoint answer: `{"checkpoint_id", "parent_id", "checkpoint", "metadata", "writes": [{"task_id",
"task_path", "idx", "channel", "type", "data"}]}`. Both PUTs answer 204, or 413 above 4 MB (before
base64). A repeated write with `idx >= 0` keeps the first value, with `idx < 0` the last. `ns` may be empty.

- `cost_usd` in `:suspend` and `/result` is the cost of this attempt; platform-api adds them up.
- `active` is true only in status `running`. After the last decision the run stays
  `waiting_approval` until the worker starts the next attempt.
- `resume.decisions` holds the approvals of the last `:suspend`, status `approved` or `denied`.
- A `:suspend` that is repeated creates no second approval.
- `:decide` errors: 403 `self_approval`, 409 `already_decided`, 409 `approval_expired`.
- The controller opens a new box for a higher `attempt` and never two at once for one run.

Checkpoints and arguments are encrypted at rest and deleted when the run ends (arguments of an
approval stay for the audit period). They hold customer text: never log them.

`GET /v1/runs/{run_id}/active` answers `{"active", "tainted"}`. policy-service marks the run before
it lets a tool with `untrusted_output` run, so the flag cannot arrive after the text. Neither value
may be cached for a write.

## Rules

policy-service fills the four docket context fields on every call and denies when it cannot:
`tainted` from `/active`, `batch_records` from the tool's `batch_field` (a list counts its items; a
missing or unreadable value is a denial), `pilot_group` from the run_token, and `approval_ids`, where
docket expects TOOL NAMES. It asks first with an empty list. When only an approval is missing it asks
again with the tool's name, and if that is allowed it spends the approval with `approvals:use`. Rules are docket's Rego in OPA. An OPA bundle that is missing or cannot be read
denies the call; a broken new bundle leaves the old one active.
The bundle also carries `data.platform_data.tools`: tenant → tool → the `schema_hash` docket approved. policy-service
lists the tool servers itself through 8411 and compares: 403 `tool_not_approved` without an approved hash, 403
`tool_schema_changed` when the served tool differs, 503 when neither can be known.

Bundle (OPS-10 builds, OPA pulls): `policy/bundle.tar.gz` in the package store, standard OPA bundle,
signed ES256 with keyid `policy-bundle`, polled every 5 to 10 seconds. docket's Rego body stays
unchanged; only the package line becomes `docket.<env>.<tenant>.<agent>.v<X>_<Y>_<Z>`, with every other
character than letters, digits and `_` replaced by `_`; two names that collide fail the build.
OPA runs beside policy-service on 127.0.0.1:8181. The one query is
`POST /v1/data/platform/authz/decision` with `input`:
`{"action": {"operation": "invoke_tool", "tool"}, "subject": {"tenant", "agent", "version", "scopes"},
"context": {"env", "pilot_group", "tainted", "batch_records", "approval_ids"}}`. Result:
`{"allow", "known", "needs_approval", "violations": [{"rule", "code"}], "policy_hash", "revision"}`;
`rule` is the number 1 to 7. No `result`, or `known: false`, is a 503 denial.

## Fleet and run lists

`GET /v1/fleet?since=&until=` (default 30 days): `{"since", "until", "agents": [{"agent", "owner",
"risk", "published_version", "runs", "completed", "failed", "cost_usd", "last_run_at",
"last_eval_score"}]}` over all runs of the tenant. `GET /v1/runs` filters: `agent`, `status`, `version`,
`created_from`, `created_to`, `before`, `limit`.

## Feedback and webhooks

`POST /v1/runs/{run_id}/feedback`: `{"label": "correct" or "wrong", "reason", "source": "user",
"expert", "rule" or "judge", "error_type"?}`, error types `wrong_answer`, `missing_information`,
`wrong_source`, `wrong_action`, `unsafe`, `other`. A person may only write `user` or, with the role `expert`, `expert`.
`GET /v1/feedback?label=&source=&agent=&since=` is the list CAT-08 and the console read.
`POST /v1/webhooks/{github|jira}`: signature checked first, raw event stored, 202, handled by the worker.

## Content

Messages, tool arguments and results live in the content store, never in a trace. A span carries the
address: `content://<run_id>/<step_id>/<part>`, part is `input`, `tools`, `output`, `arguments` or
`result`. The store masks before it writes.

| Endpoint | Caller | Notes |
|---|---|---|
| `PUT /v1/runs/{run_id}/steps/{step_id}/{part}` | box, as `/content/...` through the gateway | `{"items": [any JSON], "name": "<model or tool>"}`, 200 `{"ref", "digests"}`, 8 MB at most. The same content again is 200, other content 409 |
| `GET /v1/runs/{run_id}/steps` | person with `content_reader`, own tenant | `{"steps": [{"step_id", "kind", "name", "parts", "created_at"}]}`, no content |
| `GET /v1/runs/{run_id}/steps/{step_id}/{part}` | same | `{"ref", "items", "digests"}`. Every read is recorded, `X-Read-Reason` with it |

`input` holds the whole ordered list the model saw, never only the new message. A store that cannot be
reached does not stop a run: the step then has no address.
platform-api offers the console `GET /v1/runs/{run_id}/content` ->
`{"question", "sources": [{"title", "text"}], "answer"}` and passes the person's own token on;
403 `forbidden`, 404 `content_not_found`.

## On behalf of a user

A tool file says `acts_as`: `service` (a service account) or `user` (the rights of the person who
started the run). It is required for write and egress tools. For `user` the gateway exchanges the
run_token at the identity system (RFC 8693), with an `audience` per tool; the identity system maps the
run to the person, and the person's token never enters the box. Without token exchange
(`POLICY_TOKEN_EXCHANGE` is not `true`) a write with `acts_as: user` is refused with 403
`user_context_unavailable`.

## Code workspace

`/git/<owner>/<repo>.git/` at the gateway: run_token and grant, scope `repo:<owner>/<repo>`. The Git
server, not the agent, limits a push to the branch `agent/<run_id>`; without that limit the route must
stay off.

## Agent calls agent

An agent calls another one through the tool `agent.peer_call` (`{"agent", "input"}`), served by the
peer tool server in agent-gateway. The result is external text (`untrusted_output`).

1. policy-service checks the call like any other. Before it allows it, it stores the caller's scopes:
   `POST /v1/runs/{run_id}:ceiling` `{"scopes"}`, 204, role `service`. A failure denies the call.
2. The peer server calls `POST /v1/runs/{run_id}/children` `{"agent", "input", "call_key"}`, role
   `service`; `run_id` is the gateway's `x-run-id`. It waits and answers like `runs?wait=`. The same
   `call_key` gives the same child.
3. platform-api starts the child for the same person (`sub`, `subject_type`), tenant, env and pilot
   group, in the same trace, with `parent_run_id`, `chain` = parent's chain + agent, the parent's taint
   and `scope_ceiling` in its run_token.

- 403 `chain_too_deep` above two agents, 403 `chain_loop` for an agent already in the chain, 403
  `caller_not_allowed` unless the child's `allowed_callers` (when set) holds both the original caller and
  `agent:<calling agent>`, 403 `no_scope_ceiling` when step 1 did not happen, 423 when frozen.
- policy-service allows a scope only when it is in the child's grant and in `scope_ceiling`, and gives
  OPA that intersection.
- A child may not call write or egress tools: 403 `child_read_only`. It cannot pause for an approval.
  `/git` is closed to it with the same code.
- Budget: an agent with `agent.peer_call` in its tools runs with half of its budget; all its children
  together get the other half, each at most its own budget. Seconds: what the parent has left.
- Cancel, freeze and failure of the parent end its children. A child's cost is its own; the console
  adds up the chain.

## Changes to the catalog from the console

The console never publishes. platform-api opens a pull request in agent-catalog with a repository
credential that only it holds (branches `console/<id>`, no merge right); CI and the reviewers decide.

- `POST /v1/catalog/changes` `{"agent", "title", "files": [{"path", "content"}]}` → `{"id", "url", "status"}`,
  role `developer`. An `Idempotency-Key` gives one pull request. Paths only under `agents/<agent>/`, and
  only `agent.yaml`, `prompt.md`, `skills/**`, `evals/**`; no `..`, no links, no `agent.py`. The agent must
  belong to the caller's tenant or be new. The author's name is in the pull request, never an e-mail.
- `GET /v1/catalog/changes/{id}` → status `open`, `merged` or `closed`, and the CI checks
  `[{"name", "status", "url"}]`.
- `GET /v1/catalog/agents/{agent}/files` → the editable files on the main branch; `GET /v1/catalog/tools`
  → name, description, kind and data class of each tool definition.
- The test of a skill, `evals/skills/<skill>.yaml`, may be part of a change when `<skill>` is one of the agent's own
  skills, `agents/<agent>/skills/<skill>/`, after the change. A shared skill of `skills/` stays closed.
- A test case never holds real customer data, and masking alone does not ensure that: it removes numbers, not
  names or stories. So it takes two steps, both role `expert` and `content_reader`:
  `GET /v1/runs/{run_id}/test-case` → the draft built from the run (CAT-08), logged as a content read, stored
  nowhere. The expert rewrites question and tool data with invented values and writes the expected answer.
  `POST /v1/runs/{run_id}/test-case` `{"case", "checks": [...], "invented_data": true}` → a change as above, with
  the checks (the forms of agent-catalog's checks.yaml, at least one) under the case in `checks.yaml`, so that CI
  can judge it. 422 without the confirmation, without a valid check, without an expected answer, or while the question or a text of the tool data is still the original.

## Flows

A flow is a fixed order of agent and person steps, defined in `flow.yaml` (schema
`platform_api/flow.schema.json`, directory `FLOWS_DIR`). platform-api drives it; no agent decides the order.

- `POST /v1/flows/{tenant}/{flow}/runs` `{"input", "env", "pilot_group"}`, `Idempotency-Key` required, 202. 403 unless
  the caller may call every agent of the flow.
- `GET /v1/flow-runs?status=`, `GET /v1/flow-runs/{id}` (with its steps), `POST /v1/flow-runs/{id}:cancel`.
- `POST /v1/flow-runs/{id}/steps/{step}:decide` `{"decision": "approve" | "reject", "comment"}`, role `approver`,
  never the person who started the flow.
- Status: `running`, `waiting_person`, `completed`, `failed`, `rejected`, `cancelled`, `frozen`.
- A step is an ordinary run (trigger `flow`) for the person who started the flow. A step that receives output of
  a tainted run starts tainted. A person who does not answer in time has not agreed: the flow ends `rejected`.
