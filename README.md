# platform-ops (stage 1)

Trace ve maliyet servisi + repolar arası JSON sözleşmeleri. Agent içeriği saklamaz (içerik deposu 2. aşama).

- `POST /v1/runs` çalışma kaydı; `POST /v1/runs/{trace_id}:status`; `GET /v1/runs/{trace_id}` (zaman çizelgesi, token, maliyet); `GET /v1/runs`; `POST /v1/traces/spans`; `GET /v1/cost?agent=`.
- Sözleşmeler: `contracts/run.schema.json`, `approval.schema.json`, `agent-package.schema.json`.
- Kalıcılık: `PLATFORM_OPS_DB` (SQLite). Fiyatlar: `MODEL_INPUT_USD_PER_1K`, `MODEL_OUTPUT_USD_PER_1K`.
- Integration: `integration/{e2e_demo,run_local,eval_publish_demo}.py` (workspace-level; six sibling repos).
- Coverage of the architecture note: `COVERAGE.md`.
- Test: kök workspace'te `.venv/bin/pytest platform-ops/tests -q`.
