# Coverage of the architecture note (Taslak 5 + Notion backstage)

Audited against the two source documents: the presentation HTML (*Agent platformu mimarisi*)
and the Notion export (*Platform Mimarisi: docket + bizim ekleyeceklerimiz*). This repository is
the `platform-ops` member of the six-repo workspace `agent-platform`.

**Verdict: the Stage-1 vertical slice is implemented and verified; the full document is not
covered.** Stage 2, Stage 3, the enterprise controls and the docket-core gaps are open.

## Repositories

| Repo (GitHub, private) | Exists | Stage-1 scope | State |
|---|---|---|---|
| `platform-ops` | yes | trace + cost + contracts | done (content store/eval/archive deferred) |
| `agent-catalog` | yes | one package + test line | partial: digest/validation only, no evalkit evidence or PR bot |
| `agent-gateway` | yes | one tool, rules 1/6, masking | beyond stage 1: rules 1–7, approvals, taint, model gate; no agentgateway/token exchange/Jira-GitHub |
| `agent-runtime` | yes | read-only single agent, gateway-only egress | partial: loop + gateway-only HTTP; no container/network sandbox, no LangGraph/Copilot, no pause/resume |
| `platform-api` | yes | invoke, status, cancel | done for stage 1; webhooks/flow/approval bridge/team boundary absent |
| `agent-console` | yes | read-only run list + stop | done; editor/fleet/approval screens absent |

## Stage 1 acceptance list (HTML §Aşamalar)

| Criterion | Status | Evidence / gap |
|---|---|---|
| Written, tested, approved, published | ❌ | no editor, no docket publish/promote flow, no evalkit signed evidence; package is loaded from disk |
| Prompt + skill content version-locked, test evidence tied | 🟡 | `package_digest` locks manifest+prompt+skills+references in catalog and every run record; docket eval binding and signed evalkit evidence absent |
| Unauthorized tool denied at the gate | ✅ | gateway rule 1; e2e trace `tool.card.limit_artir` deny rule 1; unit tests |
| Trace, cost, version on the same screen | 🟡 | console shows version + cost; trace timeline only via `platform-ops /v1/runs/{id}` (not rendered in console) |
| Stop button stops the running run | 🟡 | cancel API + console button; runtime cancel checked per step and tested before first call; not exercised on a mid-flight long run |

Stage 2 (horizontal pilot: webhooks, flow/queue, resume after approval, Jira/GitHub) — **not implemented**.
Stage 3 (teams: team boundary, quotas, A2A as tools, fleet, backup drill) — **not implemented**.

## Gate rules and agent path

| Item | Status | Note |
|---|---|---|
| Rules 1,5,6,7 (deny) | ✅ | manifest tool list, sandbox→prod, freeze, pilot group; tested |
| Rules 2,3,4 (approval) | ✅ | risk≥2 write, tainted write/exfil, batch>1000; one-time approval bound to `args_digest` + trace + expiry; tested |
| Runtime pauses on approval | 🟡 | status `onay_bekliyor` + approval payload stored; no resume endpoint/UI |
| Run-time approvals UI / institutional approval bridge | ❌ | approval creation is an unauthenticated local endpoint |
| Identity on behalf (`kimin_adina`) | 🟡 | recorded in task/run/trace; no token exchange (RFC 8693), no user auth |
| Agent package fields | 🟡 | manifest/prompt/skills/references/evals/CODEOWNERS; `flow.yaml`, PR workflow, evalkit evidence absent |
| Trace metadata, no message body | ✅ | spans + attrs; no raw card/phone in spans (e2e asserts) |
| Trace content store, masking at collector, error clustering, live eval, audit archive delivery | ❌ | stage 2/3 |
| OTel GenAI semantic conventions | ❌ | custom span names `agent.run`, `model.complete`, `tool.*` |
| Contracts §11 | 🟡 | `run`, `approval`, `agent-package` schemas exist; JSON keys are English, mapping documented in workspace README |
| A2A state mapping | ✅ | `a2a_state` on task; chain/parent fields exist; actual A2A calls absent |
| AgentTeam migration | ❌ | no CHARTER converter, no webhook/poller, no dashboard migration |

## Docket core gaps from the Notion note (§12)

Not changed in `agent-registry`; platform-side mitigations in brackets.

| Gap | Status |
|---|---|
| Prompt/skill content digest in docket registry | ❌ (platform `package_digest` carried per run) |
| Eval evidence bound to the version | ❌ (catalog `evals_digest` only) |
| `audit_event.detail` inside the Merkle root | ❌ |
| Separate eval and manifest signing keys | ❌ |
| Run-time human approval inside docket | ❌ (gateway approvals only) |
| Agent code isolation in runner | ❌ (runtime process boundary; no container sandbox) |

## Packaging / run notes

- Stage-1 workspace orchestration (`scripts/e2e_demo.py`, `scripts/run_local.py`, root `pyproject.toml`)
  lives in the local workspace `~/projects/agent-platform`, not inside these standalone repos;
  each repo has its own source tree, tests and README (no per-repo `pyproject.toml` yet).
- Verified at commit `cc0c5d6`/workspace state: 17 pytest tests pass; `e2e_demo.py` → `E2E_OK`
  (allowed masked read + cost, denied rule 1 write, replay idempotency, trace spans, console HTML);
  browser console lists tasks, opens detail, zero console errors.
- Local mode is a process boundary, not a security boundary; model/tools are deterministic stubs
  unless `MODEL_MODE=http` points at LiteLLM/vLLM.
