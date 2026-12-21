# platform-ops

Trace ve maliyet servisi + repolar arası JSON sözleşmeleri. Şifreli içerik deposu, OTel toplayıcı, maskeleme, hata kümeleme ve yedek tatbikatı dahildir.

- `POST /v1/runs` çalışma kaydı; `POST /v1/runs/{trace_id}:status`; `GET /v1/runs/{trace_id}` (zaman çizelgesi, token, maliyet); `GET /v1/runs`; `POST /v1/traces/spans`; `GET /v1/cost?agent=`.
- Sözleşmeler: `contracts/run.schema.json`, `approval.schema.json`, `agent-package.schema.json`.
- Kalıcılık: `PLATFORM_OPS_DB` (SQLite). Fiyatlar: `MODEL_INPUT_USD_PER_1K`, `MODEL_OUTPUT_USD_PER_1K`.
- Integration: `integration/{e2e_demo,run_local,eval_publish_demo,k8s_demo}.py` (workspace-level; six sibling repos).
- Coverage of the architecture note: `COVERAGE.md`; §11 field mapping: `CONTRACTS.md`.
- `POST /v1/content` `{trace_id, role, content}`: içerik AES-256-GCM ile şifrelenip saklanır (`PLATFORM_CONTENT_KEY` 32 byte base64 zorunlu; yoksa 503); düz metin SQLite'a yazılmaz; `GET /v1/content/{id}` çözer.
- `POST /v1/otel/v1/traces`: OTLP/HTTP JSON toplayıcı; GenAI span'larını aynı depoya düzleştirir. Span ve OTLP alımında kart/telefon/secret maskeleme yapılır; hata span'ları `GET /v1/error-clusters` altında normalize mesaja göre kümelenir.
- `platform_ops.backup.drill(src, work)`: SQLite online backup → tar.gz → geri yükleme → `integrity_check` + tablo satır sayısı karşılaştırması; `e2e_demo.py` her koşuda tatbikatı yapar.
- `scripts/live_eval.py` canlı altın vaka raporu; WORM arşiv teslimi docket `deliver-archive` ile yapılır. Ayrıntılı durum, açık dış/prod maddeler: `COVERAGE.md` (§ Open items).
- Test: kök workspace'te `.venv/bin/pytest platform-ops/tests -q` (6 test).
