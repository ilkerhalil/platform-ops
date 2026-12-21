# Contracts — note §11 field mapping

The architecture note (§11 Sözleşmeler) names fields in Turkish. The running services use
**English JSON keys** everywhere; this file is the authoritative mapping between the note and
the wire format. Schemas for the core records live in `platform-ops/contracts/`:
`run.schema.json`, `approval.schema.json`, `agent-package.schema.json`.

Clients send the English keys. The Turkish names are documentation aliases only; the API does
not accept them as input.

## Task / run record

| Note (§11, Turkish) | Wire key | Notes |
|---|---|---|
| `takip_no` | `trace_id` (also `task_id` for stage 1) | `tkp_<12 hex>`; one id spans task, runtime run and trace |
| `ust_takip_no` | `parent_trace_id` | set on `agent.peer_call` child tasks |
| `istek_no` | `request_id` (task API: `request_no`) | idempotency key for `POST /v1/tasks` |
| `ajan` / `surum` | `agent` / `version` | package `semver` |
| `ortam` | `environment` | `sandbox`, `test`, `pilot`, `prod`; `test` skips docket resolve |
| `kimin_adina` | `caller` (= `on_behalf`) | `{type, id, act?, agent?}`; JWT bearer records `type=on_behalf` |
| `zincir` | `chain` | ordered agent list; cycle or length ≥4 rejected |
| `durum` | `status` | see status table |
| `maliyet` | `cost_usd` | summed from model spans |
| `adim` | `steps` | model+tool iterations |
| `sonuc` / `hata` | `result` / `error` | terminal outcome |
| `onay` | `approval` | pending approval payload when `onay_bekliyor` |
| `paket_ozeti` | `package_digest` | sha256 over manifest + prompt + skills + references + optional `flow.yaml` |
| `eval_ozeti` | `evals_digest` | sha256 over `evals/`; changes separately from package content |
| `pilot_grubu` | `pilot_group` | required when manifest has `pilot_groups` |
| `ekip` | `team` | derived from bearer token team, used for boundary/quota |
| — | `session_id` | optional; passed to runtime and flow child tasks for session transcript/memory |
| — | `a2a_state` | A2A mapping of `status` (below) |

### Status values and A2A mapping

| Internal `status` | Meaning | `a2a_state` |
|---|---|---|
| `sirada` | queued | `SUBMITTED` |
| `calisiyor` | running | `WORKING` |
| `onaylaniyor` | approval claim in flight (CAS) | `WORKING` |
| `onay_bekliyor` | waiting for human/tool approval | `WORKING` |
| `tamamlandi` | completed | `COMPLETED` |
| `insana_aktarildi` | handed to a human | `INPUT_REQUIRED` |
| `iptal_edildi` | cancelled | `CANCELED` |
| `durduruldu` | stopped (e.g. frozen agent rule 6) | `CANCELED` |
| `reddedildi` | denied by approver | `CANCELED` |
| `basarisiz` | failed | `FAILED` |

Stage-1 maps `trace_id` to task id; a future multi-run task may add a separate `task_id`
while keeping `trace_id` as the trace key.

## Run-time approval

| Note / concept | Wire key | Notes |
|---|---|---|
| onay kimliği | `approval_id` | one-time approval id |
| takip | `trace_id` | approval is trace-bound |
| araç | `tool` | approval is tool-bound |
| argüman özeti | `args_digest` | `sha256` over canonical `{tool, args}` |
| onaylayan | `approved_by` | human/service identity |
| tek kullanım | `single_use` | default `true` |
| son kullanma | `expires_at` | ISO-8601, default +10 min |
| kullanıldı | `used_at` | null until consumed |

An approval for one tool/argument pair never authorises another; a mismatch or reuse is
rejected. The gateway consumes a docket runtime-approval id as well when configured.

## Agent package manifest

| Note (§11, Turkish) | Manifest key | Notes |
|---|---|---|
| ajan | `agent` | lowercase name, matches directory |
| sürüm | `version` | semver |
| sahip | `owner` | team owning the package; authoring/publish team check |
| tür | `type` | `tanimsal` or `kodlu` |
| risk | `risk_level` | 0..3; ≥2 write needs approval |
| model | `model` | model id |
| sistem promptu | `system_prompt` | relative prompt file (e.g. `prompt.md`) |
| beceriler | `skills` | list of `name@version` |
| araçlar | `tools` | allowlist; anything else denied by rule 1 |
| izinli çağıranlar | `allowed_callers` | caller types allowed to invoke |
| pilot grupları | `pilot_groups` | optional; rule 7 when present |
| bütçe | `budget_usd` | optional budget |
| amaç | `purpose` | docket agent purpose |
| — | `package_digest` | computed, see below |
| — | `evals_digest` | computed over eval cases |
| — | `evals/cases.yaml` | golden cases (`id`, `input`, `expect_contains`, `must_not_contain`) |

`package_digest = sha256(canonical list of sha256(manifest.yaml, system_prompt, skills/**, references/**, flow.yaml if present))`.
Edits to prompt/skill/reference/manifest/flow change `package_digest`; edits to eval cases change
`evals_digest` only. Every task/run records the `package_digest` it ran.

## Signed eval evidence

Required before publish/approval:

| Field | Meaning |
|---|---|
| `suite` | eval suite name; must equal manifest eval suite |
| `success_rate` | 0..1 |
| `total_cases` | case count |
| `dataset_hash` | sha256 of the dataset |
| `harness_version` | e.g. `docket-evalkit-0.1.4` |
| `started_at` / `finished_at` | timezone-aware ISO-8601 |
| `suites` | per-suite results; totals must sum |
| `package_digest` | must equal catalog package digest |
| `attestation` | signature over canonical payload minus `attestation` |

## Trace / span

| Note / concept | Wire key | Notes |
|---|---|---|
| iz kimliği | `span_id` | 16 hex |
| üst iz | `parent_span_id` | run root span or parent |
| ad | `name` | `agent.run`, `model.complete`, `tool.<name>` |
| tür | `kind` | `model`, `tool`, `control` |
| başlangıç / bitiş | `start_ns` / `end_ns` | epoch nanoseconds |
| durum | `status` | `ok`, `error`, `approval_required` |
| özellikler | `attributes` | `gen_ai.*`, `aplat.trace_id`, masked values; no message body |

`GET /v1/tasks/{id}/trace` returns the run's spans, plus `children` for A2A sub-tasks.
Masking (cards, phones, secret-named keys) happens in platform-ops at span and OTLP ingest.

## Flow definition (`flow.yaml`)

Optional per package; `flow.yaml` is part of `package_digest`. Flow runs create one child task
per sequential step (or one per parallel branch) with `parent_trace_id` = flow trace, so
`/v1/tasks/{flow_id}/trace` returns the stage children and their spans.

| Field / concept | Wire key | Notes |
|---|---|---|
| akış adı | `name` | resolved by `GET /v1/flows`, `POST /v1/flows/{name}/run` |
| başlangıç | `start` | defaults to first step |
| adım sınırı | `max_steps` | 1..16; runtime also guards |
| adım | `steps[]` | `id` (unique), `agent` (existing package), `input` template |
| başarı dalı | `on_success` | next step id or `end` (default) |
| hata dalı | `on_failure` | next step id or `end` (default) |
| girdi şablonu | `input` | `{{input}}`, `{{prev}}`, `{{steps.<id>}}` |
| paralel dal | `parallel[]` | `[{id, agent, input}]`; branches run concurrently; stage succeeds only when all succeed; `max_steps` counts branches |
| akış görevi | task `flow_name` | flow name on parent task |
| adım kayıtları | task `flow_steps[]` | `{id, agent, parent_step?, status, task_id, trace_id, result, error}` |
| döngü | — | rejected at load (`FlowError`), plus `flow_max_steps_exceeded` at runtime |
| kuyruk | `QUEUE_CONCURRENCY` | in-process FIFO; default 6; `GET /v1/queue` → `concurrency, active, queued, tasks[{position}]`; `payload_json` persists queued payload |

## Session / memory (agent-runtime)

| Field / concept | Wire key | Notes |
|---|---|---|
| oturum kimliği | task/run `session_id` | optional on `POST /v1/tasks`, `POST /v1/flows/{name}/run`, runtime `POST /v1/runs`; passed to flow child tasks |
| konuşma geçmişi | runtime `session` table | one transcript per `(session_id, agent)`; only final user/assistant text, last 20 messages; no system/tool payloads |
| oturum API | `GET /v1/sessions/{id}` | `agents[{agent,messages_count,turns,updated_at}]` + `memory[]` |
| mesajlar | `GET /v1/sessions/{id}/messages?agent=` | stored transcript |
| bellek | `GET/PUT /v1/sessions/{id}/memory` | PUT `{agent,key,value}`; injected into system prompt as `## Session memory` on next run |
| silme | `DELETE /v1/sessions/{id}`, `DELETE /v1/sessions/{id}/memory/{key}?agent=` | remove transcript+memory / one key |

## AgentSandbox (Kubernetes)

| Field / concept | Wire key | Notes |
|---|---|---|
| sandbox isteği | `AgentSandbox.spec.agent` | required; other spec fields: `traceId`, `image`, `gatewayImage`, `modelMode`, `modelBaseUrl`, `opsUrl`, `otelEndpoint`, `platformApiUrl`, `ttlSeconds`, `persistence` (`enabled` default true, `size`, `storageClassName`), `labels` |
| durum | `status.phase` | `Pending`, `Starting`, `Ready`, `Failed`, `Succeeded`; also `podName`, `podIP`, `observedGeneration`, `message` |
| pod | `<name>-sandbox` Pod | runtime + gateway sidecar, localhost gateway, read-only rootfs, non-root, cap-drop ALL, no SA token |
| veri | `<name>-data` PVC | `/data` for runtime+gateway SQLite (session/memory) when persistence enabled; `enabled:false` → memory `emptyDir` |
| ağ | `<name>-egress` NetworkPolicy | egress deny-all (no egress rule); loopback works |
| yaşam döngüsü | ownerReferences | deleting CR GCs Pod, NetworkPolicy + PVC; `ttlSeconds` deletes CR; generation changes recreate Pod |

## Promotion approval (human gate)

`POST /v1/agents/{agent}/publish` with `promote: true` does not touch docket; it creates a
pending promotion request and returns `202`. Approval executes the docket
agent/version/validate/promote sequence.

| Field | Meaning |
|---|---|
| `promotion_id` | `prm_<12 hex>` |
| `agent` / `version` / `package_digest` | requested package snapshot; approval re-checks current digest |
| `eval_success_rate` / `eval_total_cases` | evidence snapshot shown on the approval screen |
| `env` / `region` / `canary_weight` | promotion target |
| `requested_by` | author/editor who requested promotion |
| `approver` | human approving/rejecting |
| `reason` | rejection reason |
| `status` | `onay_bekliyor`, `onaylaniyor`, `onaylandi`, `reddedildi` |
| `publish_result` | stored docket result after `onaylandi` |

Status changes use compare-and-set (`onay_bekliyor` → `onaylaniyor`); the loser gets
`409 promotion_not_pending`; a failed docket call releases the claim back to `onay_bekliyor`.
Approval is refused with `409 package_changed` if the catalog digest changed after the request.

## Endpoint map (stage 1 + slices)

- `platform-api` :8401 — tasks `/v1/tasks`, approval bridge `/v1/tasks/{id}/approve|deny`,
  trace `/v1/tasks/{id}/trace`, fleet `/v1/fleet`, queue `/v1/queue`, flows `/v1/flows`,
  `/v1/flows/{name}/run`,
  webhooks `/v1/webhooks/{source}`, authoring `/v1/agents/{agent}/package|draft|propose|eval|publish`,
  promotions `/v1/promotions`, `/v1/promotions/{id}/approve|reject`,
  token exchange `/v1/tokens/exchange|verify`.
- `platform-ops` :8404 — `/v1/runs`, `/v1/traces/spans`, `/v1/otel/v1/traces`,
  `/v1/content`, `/v1/error-clusters`, `/v1/cost`.
- `agent-runtime` :8403 — `/v1/runs`, `/v1/runs/{id}/cancel|resume`, sessions
  `/v1/sessions/{id}`, `/v1/sessions/{id}/messages`, `/v1/sessions/{id}/memory`.
- `agent-gateway` :8402 — `/v1/tools/call`, `/v1/model/complete`, `/v1/approvals`,
  `/v1/agentgateway/tools`, `/v1/agents/{agent}/freeze`.

## Related

- Schemas: `platform-ops/contracts/*.schema.json`
- Kubernetes operator: `agent-runtime/k8s/README.md` (`AgentSandbox` CRD/RBAC/operator manifests)
- Coverage and open gaps: `platform-ops/COVERAGE.md`
- Workspace summary: `README.md`
