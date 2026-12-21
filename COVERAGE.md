# Coverage of the architecture note (Taslak 5 + Notion backstage)

Audited against the two source documents: the presentation HTML (*Agent platformu mimarisi*)
and the Notion export (*Platform Mimarisi: docket + bizim ekleyeceklerimiz*). This repository is
the `platform-ops` member of the six-repo workspace `agent-platform`.

**Verdict: Stage 1 is implemented end to end (signed eval + docket publish) and the Stage-2
acceptance slice is now implemented too (webhook HMAC, approval pause/resume, team isolation and
quota, console trace/approval/fleet).** Still open: Stage 3 (self-service editor, A2A, backup
drill), AgentTeam migration, and the remaining docket-core gaps.

## Repositories

| Repo (GitHub, private) | Exists | Stage-1 scope | State |
|---|---|---|---|
| `platform-ops` | yes | trace + cost + contracts | done + encrypted content store (AES-256-GCM), SQLite backup/restore drill; WORM archive delivery/live eval still deferred |
| `agent-catalog` | yes | one package + test line | package digest + eval export + docket manifest CLI (carries content_digest + skill_digests); signed evalkit run is in the pipeline |
| `agent-gateway` | yes | one tool, rules 1/6, masking | beyond stage 1: rules 1–7, approvals, taint, model gate; Jira/GitHub HTTP adapters when env configured, stub otherwise; no agentgateway/token exchange |
| `agent-runtime` | yes | read-only single agent, gateway-only egress | loop + approval suspend/resume (`onay_bekliyor` → `POST /runs/{id}/resume`); still no container sandbox, LangGraph/Copilot adapters, memory |
| `platform-api` | yes | invoke, status, cancel | done + publish, webhook HMAC, approval bridge, team tokens/quota/boundary, fleet, trace; flow engine and A2A absent |
| `agent-console` | yes | read-only run list + stop | done + trace table, approve/deny buttons, fleet line, new-run form; agent authoring editor and institutional approval screen absent |

## Stage 1 acceptance list (HTML §Aşamalar)

| Criterion | Status | Evidence / gap |
|---|---|---|
| Written, tested, approved, published | 🟡 | package files + 3 golden cases; docket-evalkit 0.1.3 runs them against the live platform (3/3), signs the result, platform-api validates and promotes to docket `pilot` (`state=candidate`, resolve 200 version 1.0.0). Missing: editor/PR flow and a human approval screen (initial promotion needs no approver) |
| Prompt + skill content version-locked, test evidence tied | ✅ | `package_digest` (manifest+prompt+skills+references) in every run record; `evals_digest` separate; signed eval result is stored on the docket version via `:validate` with `EVAL_REQUIRE_ATTESTATION=true`. Docket itself still does not verify the content digest |
| Unauthorized tool denied at the gate | ✅ | gateway rule 1; e2e trace `tool.card.limit_artir` deny rule 1; unit tests |
| Trace, cost, version on the same screen | ✅ | console shows version + cost + fleet line and renders the ops span table for the selected task |
| Stop button stops the running run | 🟡 | cancel API + console button; runtime cancel checked per step and tested before first call; not exercised on a mid-flight long run |

Stage 2 (horizontal pilot: webhooks, flow/queue, resume after approval, Jira/GitHub):

| Criterion | Status | Evidence / gap |
|---|---|---|
| Waiting work uses no model/tool resources and resumes on the event | ✅ | approval suspend stores state in `run.state_json`; `approve` creates one-time gateway approval and calls runtime resume → `tamamlandi` |
| Same event twice runs once | ✅ | `/v1/webhooks/{source}` HMAC signature + delivery-id `request_no`; replay returns same task |
| Write approval matches the approved content exactly | ✅ | approval bound to `args_digest` + trace + tool + one-time; tests reject args mismatch and reuse |
| Same tasks no worse than AgentTeam | ❌ | no AgentTeam comparison |

Stage 3 (teams: team boundary, quotas, A2A as tools, fleet, backup drill):

| Criterion | Status | Evidence / gap |
|---|---|---|
| Two teams publish without platform help | ❌ | no self-service authoring/editor; publish is an API call |
| One team cannot see another's data | ✅ | `PLATFORM_API_TOKENS` team claim; task list/get/cancel/approve scoped; cross-team `request_no` → 409; tested |
| Agents call each other as tools, one trace | ❌ | chain/parent fields exist, no A2A execution |
| Backup restore drill | ✅ | `platform_ops.backup.drill`: SQLite online backup → tar.gz → restore → `integrity_check` + table row-count match; runs in e2e |

## Gate rules and agent path

| Item | Status | Note |
|---|---|---|
| Rules 1,5,6,7 (deny) | ✅ | manifest tool list, sandbox→prod, freeze, pilot group; tested |
| Rules 2,3,4 (approval) | ✅ | risk≥2 write, tainted write/exfil, batch>1000; one-time approval bound to `args_digest` + trace + expiry; tested |
| Runtime pauses on approval | ✅ | `onay_bekliyor` + pending state saved; `POST /v1/runs/{trace_id}/resume` continues the pending call |
| Run-time approvals UI / institutional approval bridge | ✅ / ❌ | console Onayla/Reddet → platform-api `/approve` `/deny` → gateway one-time approval; optional `GATEWAY_APPROVAL_TOKEN`; no institutional approval-system adapter |
| Webhook receiver | ✅ | HMAC `X-Hub-Signature-256`/`X-Signature`, `WEBHOOK_SECRET` required, delivery-id idempotency |
| Team boundary and quota | ✅ | `PLATFORM_API_TOKENS`, `TEAM_QUOTAS`, `/v1/fleet`; tasks scoped |
| Authoring editor | ❌ | console can start a run, not edit prompt/skill packages |
| Identity on behalf (`kimin_adina`) | 🟡 | recorded in task/run/trace; no token exchange (RFC 8693), no user auth |
| Agent package fields | 🟡 | manifest/prompt/skills/references/evals/CODEOWNERS, purpose; `flow.yaml`, PR workflow absent |
| Trace metadata, no message body | ✅ | spans + attrs; no raw card/phone in spans (e2e asserts) |
| Encrypted content store | ✅ | platform-ops `/v1/content` AES-256-GCM (AAD=trace_id, key `PLATFORM_CONTENT_KEY` required); plaintext not stored; tests assert ciphertext |
| Trace content store, masking at collector, error clustering, live eval, audit archive delivery | 🟡 / ❌ | encrypted content store exists; collector-side masking, error clustering, live eval and WORM archive delivery still open |
| OTel GenAI semantic conventions | 🟡 | spans carry `gen_ai.operation.name`, `gen_ai.system`, `gen_ai.request.model`, `gen_ai.tool.name`, `gen_ai.agent.name`; no OTel exporter/collector deployment |
| Contracts §11 | 🟡 | `run`, `approval`, `agent-package` schemas exist; JSON keys are English, mapping documented in workspace README |
| A2A state mapping | ✅ | `a2a_state` on task; chain/parent fields exist; actual A2A calls absent |
| AgentTeam migration | ❌ | no CHARTER converter, no webhook/poller, no dashboard migration |
| Signed eval evidence produced and verified | ✅ | docket-evalkit 0.1.3 (fixes extras-after-signing bug); attestation verified locally and by docket validate |
| Publish to docket (agent, version, validate, promote) | ✅ | `POST /v1/agents/{agent}/publish`; verified against docket 0.10.2 with `EVAL_REQUIRE_ATTESTATION=true`; resolve `pilot` returns 1.0.0 |

## Docket core gaps from the Notion note (§12)

| Gap | Status |
|---|---|
| Prompt/skill content digest in docket registry | ✅ manifest `content_digest` + `skill_digests`; validate refuses eval evidence whose signed `package_digest` differs (`eval_content_mismatch`) |
| Eval evidence bound to the version | ✅ closed: signed evalkit result stored on the docket version with `EVAL_REQUIRE_ATTESTATION=true`; evalkit 0.1.4 records `package_digest` |
| `audit_event.detail` inside the Merkle root | ✅ leaf includes canonical `detail_hash`; transparency/archive tests pass |
| Separate eval and manifest signing keys | ✅ server: `EVAL_SIGNING_KEY` gives eval attestations their own HMAC kid (`eval`), falling back to the manifest signer when empty; demo can sign evalkit with `REGISTRY_EVAL_KEY` distinct from `REGISTRY_SIGNING_KEY` |
| Run-time human approval inside docket | ❌ (gateway approvals only) |
| Agent code isolation in runner | ❌ (runtime process boundary; no container sandbox) |

## Packaging / run notes

- Each repo now has its own `pyproject.toml`; fresh-venv editable install of all six and per-repo
  `pytest -q` was verified: 27 tests total (4+4+6+3+9+1). `platform-api` depends on the sibling
  `agent-catalog` package (`pip install -e ../agent-catalog`). `agent-catalog/contracts/` carries a
  copy of the package schema so its tests do not need a sibling checkout.
- Workspace orchestration is in `platform-ops/integration/` (`e2e_demo.py`, `run_local.py`,
  `eval_publish_demo.py`) and expects the six sibling repos under one workspace root.
- Verified: 27 pytest tests pass; `e2e_demo.py` → `E2E_OK` (masked read, rule 1 deny, approval
  suspend→approve→resume, deny→`reddedildi`, trace endpoint, SQLite backup/restore drill); `eval_publish_demo.py` →
  `PUBLISH_OK` with `3/3` cases, signed evidence carrying `package_digest`, docket `state=candidate`, resolve version `1.0.0`;
  browser console lists tasks, renders 3 trace rows, opens the approval box, clicking Onayla moves
  the task to `tamamlandi`, zero console errors.
- Local mode is a process boundary, not a security boundary; model/tools are deterministic stubs
  unless `MODEL_MODE=http` points at LiteLLM/vLLM. Docket catalog seeding is an explicit step in the
  demo script (team, tools with required scopes, skill, model) — publish itself stays fail-closed on
  the docket gate.
