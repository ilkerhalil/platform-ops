# Coverage of the architecture note (Taslak 5 + Notion backstage)

Audited against the two source documents: the presentation HTML (*Agent platformu mimarisi*)
and the Notion export (*Platform Mimarisi: docket + bizim ekleyeceklerimiz*). This repository is
the `platform-ops` member of the six-repo workspace `agent-platform`.

**Verdict: the Stage-1 vertical slice is implemented end to end, including signed eval evidence
and a docket publish/promote/resolve path. The full document is still not covered:** Stage 2,
Stage 3, most enterprise controls and the remaining docket-core gaps are open.

## Repositories

| Repo (GitHub, private) | Exists | Stage-1 scope | State |
|---|---|---|---|
| `platform-ops` | yes | trace + cost + contracts | done (content store/eval/archive deferred) |
| `agent-catalog` | yes | one package + test line | package digest + eval export + docket manifest CLI; signed evalkit run is in the pipeline |
| `agent-gateway` | yes | one tool, rules 1/6, masking | beyond stage 1: rules 1–7, approvals, taint, model gate; no agentgateway/token exchange/Jira-GitHub |
| `agent-runtime` | yes | read-only single agent, gateway-only egress | partial: loop + gateway-only HTTP; no container/network sandbox, no LangGraph/Copilot, no pause/resume |
| `platform-api` | yes | invoke, status, cancel | done + `POST /v1/agents/{agent}/publish` (agent → version → validate → promote); webhooks/flow/team absent |
| `agent-console` | yes | read-only run list + stop | done; editor/fleet/approval screens absent |

## Stage 1 acceptance list (HTML §Aşamalar)

| Criterion | Status | Evidence / gap |
|---|---|---|
| Written, tested, approved, published | 🟡 | package files + 3 golden cases; docket-evalkit 0.1.3 runs them against the live platform (3/3), signs the result, platform-api validates and promotes to docket `pilot` (`state=candidate`, resolve 200 version 1.0.0). Missing: editor/PR flow and a human approval screen (initial promotion needs no approver) |
| Prompt + skill content version-locked, test evidence tied | ✅ | `package_digest` (manifest+prompt+skills+references) in every run record; `evals_digest` separate; signed eval result is stored on the docket version via `:validate` with `EVAL_REQUIRE_ATTESTATION=true`. Docket itself still does not verify the content digest |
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
| Agent package fields | 🟡 | manifest/prompt/skills/references/evals/CODEOWNERS, purpose; `flow.yaml`, PR workflow absent |
| Trace metadata, no message body | ✅ | spans + attrs; no raw card/phone in spans (e2e asserts) |
| Trace content store, masking at collector, error clustering, live eval, audit archive delivery | ❌ | stage 2/3 |
| OTel GenAI semantic conventions | ❌ | custom span names `agent.run`, `model.complete`, `tool.*` |
| Contracts §11 | 🟡 | `run`, `approval`, `agent-package` schemas exist; JSON keys are English, mapping documented in workspace README |
| A2A state mapping | ✅ | `a2a_state` on task; chain/parent fields exist; actual A2A calls absent |
| AgentTeam migration | ❌ | no CHARTER converter, no webhook/poller, no dashboard migration |
| Signed eval evidence produced and verified | ✅ | docket-evalkit 0.1.3 (fixes extras-after-signing bug); attestation verified locally and by docket validate |
| Publish to docket (agent, version, validate, promote) | ✅ | `POST /v1/agents/{agent}/publish`; verified against docket 0.10.2 with `EVAL_REQUIRE_ATTESTATION=true`; resolve `pilot` returns 1.0.0 |

## Docket core gaps from the Notion note (§12)

| Gap | Status |
|---|---|
| Prompt/skill content digest in docket registry | ❌ (platform `package_digest` carried per run; not checked by docket) |
| Eval evidence bound to the version | ✅ closed: signed evalkit result stored on the docket version with `EVAL_REQUIRE_ATTESTATION=true` |
| `audit_event.detail` inside the Merkle root | ❌ |
| Separate eval and manifest signing keys | ❌ (same HMAC key in the local demo) |
| Run-time human approval inside docket | ❌ (gateway approvals only) |
| Agent code isolation in runner | ❌ (runtime process boundary; no container sandbox) |

## Packaging / run notes

- Each repo now has its own `pyproject.toml`; fresh-venv editable install of all six and per-repo
  `pytest -q` was verified: 21 tests total (2+4+6+2+6+1). `platform-api` depends on the sibling
  `agent-catalog` package (`pip install -e ../agent-catalog`). `agent-catalog/contracts/` carries a
  copy of the package schema so its tests do not need a sibling checkout.
- Workspace orchestration is in `platform-ops/integration/` (`e2e_demo.py`, `run_local.py`,
  `eval_publish_demo.py`) and expects the six sibling repos under one workspace root.
- Verified: 21 pytest tests pass; `e2e_demo.py` → `E2E_OK`; `eval_publish_demo.py` →
  `PUBLISH_OK` with `3/3` cases, signed evidence, docket `state=candidate`, resolve version `1.0.0`;
  browser console lists tasks, opens detail, zero console errors.
- Local mode is a process boundary, not a security boundary; model/tools are deterministic stubs
  unless `MODEL_MODE=http` points at LiteLLM/vLLM. Docket catalog seeding is an explicit step in the
  demo script (team, tools with required scopes, skill, model) — publish itself stays fail-closed on
  the docket gate.
