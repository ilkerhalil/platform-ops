# Coverage of the architecture note (Taslak 5 + Notion backstage)

Audited against the two source documents: the presentation HTML (*Agent platformu mimarisi*)
and the Notion export (*Platform Mimarisi: docket + bizim ekleyeceklerimiz*). This repository is
the `platform-ops` member of the six-repo workspace `agent-platform`.

**Verdict: both partial headings are closed and the local code gaps are closed** — self-service
publish runs the signed eval itself (`POST /v1/agents/{agent}/eval`, no CLI step), AgentTeam
migration has an idempotent inbox poller/ledger/escaped HTML dashboard and a comparison harness,
collector-side masking + error clustering, WORM delivery (real RustFS Object Lock COMPLIANCE
verified), sequential/parallel flows, an in-process task queue, persistent sessions/memory, and a
Kubernetes `AgentSandbox` operator with PVC-backed session persistence. **Remaining items are
external integrations or production hardening**: a real AgentTeam baseline export, a live
AgentTeam API adapter, bank-side approval integration, a provisioned S3 Object Lock bucket, real
agentgateway/Copilot sidecars, a distributed queue, and end-user login/bank approval UI.

## Repositories

| Repo (GitHub, private) | Exists | Stage-1 scope | State |
|---|---|---|---|
| `platform-ops` | yes | trace + cost + contracts | done + encrypted content store, collector masking + error clusters, OTel collector, backup/restore drill |
| `agent-catalog` | yes | one package + test line | package digest + eval export + docket manifest CLI; AgentTeam importer/poller/ledger/dashboard + comparison harness |
| `agent-gateway` | yes | one tool, rules 1/6, masking | beyond stage 1: rules 1–7, approvals, taint, model gate; Jira/GitHub adapters; agentgateway discovery; langgraph/copilot sidecar adapter |
| `agent-runtime` | yes | read-only single agent, gateway-only egress | loop + approval suspend/resume; OTLP export; container/network sandbox images; Kubernetes `AgentSandbox` operator (hardened Pod, egress deny-all, PVC persistence); session transcript + memory API |
| `platform-api` | yes | invoke, status, cancel | done + publish, self-service draft/propose/eval/publish, webhook HMAC, approval bridge, team tokens/quota, fleet, trace, A2A, RFC 8693 exchange, flow runner (sequential + parallel), in-process queue, `session_id` pass-through |
| `agent-console` | yes | read-only run list + stop | done + trace table (flow children), approve/deny buttons, fleet line, queue line, new-run/flow forms with optional session, authoring UI (load/draft/propose/eval/publish), promotion approval screen (Yayın Onayları); bank-side approval integration absent |

## Stage 1 acceptance list (HTML §Aşamalar)

| Criterion | Status | Evidence / gap |
|---|---|---|
| Written, tested, approved, published | ✅ | package files + 3 golden cases; self-service `/eval` runs docket-evalkit 0.1.4 against the live platform (3/3) and signs the evidence; `/draft` + `/propose` + authoring UI; promotion now requires a human approval (`202` pending request → `/v1/promotions/{id}/approve|reject`, console "Yayın Onayları" screen) and approval executes docket validate/promote; docket `state=candidate` in pilot |
| Prompt + skill content version-locked, test evidence tied | ✅ | `package_digest` (manifest+prompt+skills+references) in every run record; `evals_digest` separate; signed eval result is stored on the docket version via `:validate` with `EVAL_REQUIRE_ATTESTATION=true`. Docket itself still does not verify the content digest |
| Unauthorized tool denied at the gate | ✅ | gateway rule 1; e2e trace `tool.card.limit_artir` deny rule 1; unit tests |
| Trace, cost, version on the same screen | ✅ | console shows version + cost + fleet line and renders the ops span table for the selected task |
| Stop button stops the running run | ✅ | cancel API + console button; runtime cancel checked per step; mid-flight test cancels during a slow model call and asserts only the model span is emitted and no tool runs; the in-flight HTTP call itself completes before the step boundary |

Stage 2 (horizontal pilot: webhooks, flow/queue, resume after approval, Jira/GitHub):

| Criterion | Status | Evidence / gap |
|---|---|---|
| Waiting work uses no model/tool resources and resumes on the event | ✅ | approval suspend stores state in `run.state_json`; `approve` creates one-time gateway approval and calls runtime resume → `tamamlandi` |
| Same event twice runs once | ✅ | `/v1/webhooks/{source}` HMAC signature + delivery-id `request_no`; replay returns same task |
| Write approval matches the approved content exactly | ✅ | approval bound to `args_digest` + trace + tool + one-time; tests reject args mismatch and reuse |
| Flow/queue: queued and parallel work | ✅ | sequential `flow.yaml` + parallel branches (`claim-flow`, `claim-parallel-flow`); in-process FIFO queue with `QUEUE_CONCURRENCY`, `/v1/queue`, cancel-before-start, `payload_json` recovery; distributed queue remains out of scope |
| Same tasks no worse than AgentTeam | 🟡 | `scripts/compare_agentteam.py` + `agent_catalog.benchmark` compare our live results with an AgentTeam baseline export (rate, delta, per-case regressions, no-worse verdict; tests). A real AgentTeam baseline export is not present in this workspace |

Stage 3 (teams: team boundary, quotas, A2A as tools, fleet, backup drill):

| Criterion | Status | Evidence / gap |
|---|---|---|
| Two teams publish without platform help | ✅ | self-service `/draft` (`expected_digest` CAS) + `/propose` (throwaway `git worktree`, shared checkout untouched) + `/eval` (platform runs signed docket-evalkit against itself, no CLI) + `/publish`; `eval_publish_demo.py` uses `/eval` (3/3) |
| One team cannot see another's data | ✅ | `PLATFORM_API_TOKENS` team claim; task list/get/cancel/approve scoped; team-scoped draft/propose; cross-team `request_no` → 409; tested |
| Agents call each other as tools, one trace | ✅ | `agent.peer_call` → platform-api task with `parent_trace_id` + chain (cycle/depth guard); `claim-coordinator` calls `claim-triage`; parent trace returns child spans; e2e |
| Backup restore drill | ✅ | `platform_ops.backup.drill`: SQLite online backup → tar.gz → restore → `integrity_check` + table row-count match; runs in e2e |

## Gate rules and agent path

| Item | Status | Note |
|---|---|---|
| Rules 1,5,6,7 (deny) | ✅ | manifest tool list, sandbox→prod, freeze, pilot group; tested |
| Rules 2,3,4 (approval) | ✅ | risk≥2 write, tainted write/exfil, batch>1000; one-time approval bound to `args_digest` + trace + expiry; tested |
| Runtime pauses on approval | ✅ | `onay_bekliyor` + pending state saved; `POST /v1/runs/{trace_id}/resume` continues the pending call |
| Run-time approvals UI | ✅ | console Onayla/Reddet → platform-api `/approve` `/deny` → gateway one-time approval + docket runtime approval when `DOCKET_URL` is set; optional `GATEWAY_APPROVAL_TOKEN` |
| Institutional approval-system bridge | ❌ | internal approve/deny and docket runtime approvals exist; no external bank workflow adapter |
| Webhook receiver | ✅ | HMAC `X-Hub-Signature-256`/`X-Signature`, `WEBHOOK_SECRET` required, delivery-id idempotency |
| Team boundary and quota | ✅ | `PLATFORM_API_TOKENS`, `TEAM_QUOTAS`, `/v1/fleet`; tasks scoped |
| Authoring editor | ✅ | console "Agent Düzenle": package load (`GET /v1/agents/{agent}/package`), prompt/skill edit, draft save with `expected_digest`, propose, eval, publish (eval evidence digest checked before publish); API team-scoped; browser-tested load→save→eval→propose with zero errors |
| Identity on behalf (`kimin_adina`) | ✅ | recorded in task/run/trace; RFC 8693 exchange/verify; exchanged JWT accepted as API bearer with signature/exp/iss/aud/team checks, task scope + agent scope; caller recorded as `on_behalf` from claims; static service tokens still work; no end-user login UI |
| Agent package fields | ✅ | manifest/prompt/skills/references/evals/CODEOWNERS, purpose and optional `flow.yaml`; `flow.yaml` is in `package_digest`; flow validates step ids, agents, transitions, max_steps and rejects cycles |
| Trace metadata, no message body | ✅ | spans + attrs; no raw card/phone in spans (e2e asserts) |
| Encrypted content store | ✅ | platform-ops `/v1/content` AES-256-GCM (AAD=trace_id, key `PLATFORM_CONTENT_KEY` required); plaintext not stored; tests assert ciphertext |
| Collector-side masking and error clustering | ✅ | platform-ops masks cards/phones/secrets at span and OTLP ingest; error spans aggregate into `/v1/error-clusters` by normalized message+span fingerprint; test |
| External WORM appliance / S3 Object Lock | ✅ | `docket deliver-archive --s3` (`deliver_worm_s3`): verifies archive, SigV4 PUT with `x-amz-object-lock-mode: COMPLIANCE` + retain-until + sha256 metadata for archive/manifest/receipt; tested against a local capture server and against real **RustFS** Object Lock (locked version reports COMPLIANCE, version DELETE returns AccessDenied). Local stack: `agentic-framework/ops/worm-s3` (MinIO images are no longer pullable); S3 bucket still not provisioned in production |
| OTel GenAI semantic conventions | ✅ | spans carry `gen_ai.*` attributes; runtime exports OTLP/HTTP JSON to `OTEL_EXPORTER_OTLP_ENDPOINT`; platform-ops `/v1/otel/v1/traces` flattens it into the same store (test) |
| Live eval loop | ✅ | `scripts/live_eval.py`: golden cases through the live API, pass/fail report + report digest, threshold exit code; e2e asserts 3/3 |
| WORM audit archive delivery | ✅ | `docket deliver-archive --worm-dir`: verify archive + signed root, copy read-only bundle + `receipt.json`, 0444 files / 0555 dir; test |
| agentgateway compatibility | ✅ | gateway `GET /v1/agentgateway/tools` metadata discovery; tool invoke remains the gated `/v1/tools/call` |
| RFC 8693 token exchange | ✅ | platform-api `/v1/tokens/exchange` (team subject token → 300s audience/agent-scoped JWT with `act` claim) and `/v1/tokens/verify`; `TOKEN_EXCHANGE_KEY` fail-closed; test |
| LangGraph / Copilot adapters | ✅ | gateway `MODEL_MODE=langgraph|copilot` → `LANGGRAPH_URL`/`COPILOT_URL` sidecar `/v1/complete` with the same planner protocol; missing URL 503, invalid reply 502; tested with fake sidecar |
| Contracts §11 | ✅ | `run`, `approval`, `agent-package` schemas plus `CONTRACTS.md` mapping for task/run, approval, package, eval, trace, promotion and statuses; JSON keys stay English |
| A2A state mapping | ✅ | `a2a_state` on task; `agent.peer_call` executes a child task with `parent_trace_id`/chain; parent `/trace` returns child spans |
| Session / memory persistence | ✅ | runtime `session`+`memory` tables (`session_id` on run/task/flow); history and memory injected into the model; APIs `/v1/sessions/{id}`, `/messages`, `/memory`; only user/assistant text persisted (no tool payloads); approval resume keeps session; K8s `persistence` PVC (`<name>-data`) survives Pod recreation (`k8s_demo.py` asserts 4 messages after recreate); ephemeral `persistence.enabled:false` still available |
| Kubernetes AgentSandbox operator | ✅ | `agent_runtime.k8s_operator` watches `AgentSandbox` CRs and creates a hardened runtime+gateway Pod + deny-all-egress NetworkPolicy (ownerReferences GC, TTL, generation recreate, status); kind drill `scripts/k8s_demo.py` → `K8S_OK` with run inside pod, egress blocked (DNS + direct IP), restricted securityContext, GC; unit tests for builders/reconcile |
| Task queue | ✅ | in-process FIFO queue; `QUEUE_CONCURRENCY` (default 6, 1..32); queued tasks stay `sirada`; cancel removes a queued task before it starts; payload persisted in `payload_json` and `sirada` tasks requeued at startup; `GET /v1/queue` (team-scoped positions); console queue line; tests (FIFO, limit, cancel) |
| Flow execution | ✅ | `flow.yaml` (`name`, `start`, `max_steps`, steps with `id/agent/input/on_success/on_failure` or `parallel: [{id,agent,input}]`); platform-api `GET /v1/flows`, `POST /v1/flows/{name}/run`; sequential child tasks or concurrent parallel branches under a parent flow trace, `{{input}}`/`{{prev}}`/`{{steps.id}}` templates, `on_failure` branch, max_steps guard (branches count), cancel propagation, flow form + step spans in console; tests and e2e (claim-flow 2 steps, claim-parallel-flow 2 branches + merge) |
| AgentTeam migration | ✅ | `import-agentteam` converter + `migrate-poll` idempotent inbox poller (sha256 ledger, bundles, failed rows) + `render_dashboard` escaped static HTML; CLI `--watch`; tests. Inbox is the adapter point (no real AgentTeam API in workspace) |
| Signed eval evidence produced and verified | ✅ | docket-evalkit 0.1.4 (fixes extras-after-signing bug, records package_digest); attestation verified locally and by docket validate |
| Publish to docket (agent, version, validate, promote) | ✅ | `POST /v1/agents/{agent}/publish`; verified against docket 0.10.2 with `EVAL_REQUIRE_ATTESTATION=true`; resolve `pilot` returns 1.0.0 |

## Docket core gaps from the Notion note (§12)

| Gap | Status |
|---|---|
| Prompt/skill content digest in docket registry | ✅ manifest `content_digest` + `skill_digests`; validate refuses eval evidence whose signed `package_digest` differs (`eval_content_mismatch`) |
| Eval evidence bound to the version | ✅ closed: signed evalkit result stored on the docket version with `EVAL_REQUIRE_ATTESTATION=true`; evalkit 0.1.4 records `package_digest` |
| `audit_event.detail` inside the Merkle root | ✅ leaf includes canonical `detail_hash`; transparency/archive tests pass |
| Separate eval and manifest signing keys | ✅ server: `EVAL_SIGNING_KEY` gives eval attestations their own HMAC kid (`eval`), falling back to the manifest signer when empty; demo can sign evalkit with `REGISTRY_EVAL_KEY` distinct from `REGISTRY_SIGNING_KEY` |
| Run-time human approval inside docket | ✅ | registry `/v1/runtime-approvals` (request/decide/consume, single-use, trace+tool+args-bound, audited); platform-api creates/decides on approve/deny; gateway consumes the docket approval before allowing a tool when `DOCKET_URL` is set; test + migrations 028 |
| Agent code isolation in runner | ✅ | Dockerfiles; `scripts/sandbox_demo.py`: runtime + gateway on `--internal` network, read-only rootfs, non-root, cap-drop ALL, no-new-privileges; external egress blocked and loop still works (`SANDBOX_OK`) |

## Open items (external / production)

| Item | State | Note |
|---|---|---|
| AgentTeam baseline export | 🟡 | comparison harness + tests ready; real result export absent |
| AgentTeam live API adapter | ❌ | inbox import/poller is the adapter point; no live API client |
| Bank approval-system bridge | ❌ | internal approve/deny + docket runtime approvals + promotion approval screen exist; no bank workflow adapter |
| Production S3 Object Lock bucket | ❌ | SigV4 COMPLIANCE path verified against real RustFS; no provisioned bucket |
| Real agentgateway server | ❌ | metadata discovery + gated tool call compatible; real server not wired |
| Real Copilot / LangGraph sidecar | ❌ | `/v1/complete` adapters tested with fake sidecar; no real service |
| Distributed/durable queue | ❌ | in-process FIFO + startup requeue; no Redis/Rabbit/SQS |
| End-user login / bank-side approval UI | ❌ | static service tokens + exchanged JWT; no user login UI |
| Live console publish against a real docket | 🟡 | API/UI + `eval_publish_demo.py` verified; console publish with live docket not run end to end |

## Packaging / run notes

- Each repo now has its own `pyproject.toml`; fresh-venv editable install of all six and per-repo
  `pytest -q` was verified: 53 tests total (6+8+7+9+22+1). `platform-api` depends on the sibling
  `agent-catalog` package (`pip install -e ../agent-catalog`). `agent-catalog/contracts/` carries a
  copy of the package schema so its tests do not need a sibling checkout.
- Workspace orchestration is in `platform-ops/integration/` (`e2e_demo.py`, `run_local.py`,
  `eval_publish_demo.py`, `k8s_demo.py`) and expects the six sibling repos under one workspace root.
- Verified: 53 pytest tests pass; `e2e_demo.py` → `E2E_OK` (masked read, rule 1 deny, approval
  suspend→approve→resume, deny→`reddedildi`, trace endpoint, sequential + parallel flow, `e2e-session`
  with 4 messages + memory, SQLite backup/restore drill); `eval_publish_demo.py` → `EVIDENCE_OK`
  (3/3, signed evidence carrying `package_digest`) without a docket, or `PUBLISH_OK` against a
  running docket with `state=candidate` and resolve version `1.0.0`;
  `k8s_demo.py` → `K8S_OK` on kind (`aplat` cluster): AgentSandbox CR → hardened runtime+gateway Pod +
  deny-all-egress NetworkPolicy + `-data` PVC, task run via `kubectl exec` returns `12.450 TL`,
  external egress blocked, Pod recreated after spec change while the session retains 4 messages,
  deleting the CR garbage-collects Pod and PVC.
  `e2e_demo.py` also verifies `e2e-session` has 4 messages after a second task and stores memory via
  `/v1/sessions/e2e-session/memory`.
  browser console lists tasks, renders 3 trace rows, opens the approval box, clicking Onayla moves
  the task to `tamamlandi`, zero console errors.
- Local mode is a process boundary, not a security boundary; model/tools are deterministic stubs
  unless `MODEL_MODE=http` points at LiteLLM/vLLM. Docket catalog seeding is an explicit step in the
  demo script (team, tools with required scopes, skill, model) — publish itself stays fail-closed on
  the docket gate.
