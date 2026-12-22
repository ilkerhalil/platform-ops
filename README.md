# platform-ops

Shared contracts, deployment files, the OTel Collector and the local environment of the agent
platform. `CONTRACTS.md` says how the repos fit together.

```
contracts/    the platform-contracts package (its own tests)
otel/         collector.yaml (traces in, masked, to Langfuse) and platform-metrics.yaml
deploy/       Helm chart, deploy.sh, Langfuse values, alerts and dashboards
local/        docker compose with stand-ins, seed and smoke scripts
tests/        tests of the files above, against real containers
```

The repos are checked out next to each other; the local environment and `deploy.sh` build and read
from `../agent-*`.

## Commands

```
make test           # contract tests, then Collector, alert and chart tests (Docker)
make test-cluster   # network rules in a throw-away k3s container
make lint
make up seed smoke  # the whole platform on this machine; make down
make up MONITORING=1 seed smoke smoke-monitoring
make up LANGFUSE=1 seed smoke-langfuse     # needs about 4 GB free
make up MODEL=local                        # a small real model (Ollama) instead of the fixed one
deploy/deploy.sh test|pilot                # see the header of the script
```

Local ports: platform-api 8401, agentgateway 8410, LiteLLM 4000, docket 8100, Collector
4317/4318, Prometheus 9090, Grafana 3001, Langfuse 3000 (login in `local/.state/`).
Keys are generated into `local/.state/` on the first `make up` and reused; `make down` keeps them.

Not in the local environment: `runtime-controller` and boxes, which need Kubernetes. The smoke
script plays the box.

## What the Collector does to a trace

`runner.*` names become contract names; attributes outside the contract, event attributes, status
messages, scope attributes and trace state are removed; a span with links is dropped; a value with
whitespace becomes `[REDACTED]`; names with free text become `span` or `event`.

### Masking compared with `platform_contracts.mask_value`

OTTL has no checksums and no lookarounds, so the Collector masks by shape:

| | `mask_value` | Collector |
|---|---|---|
| IBAN, phone | by format | same |
| Card, TCKN | only with a valid checksum | every 13-19 / 11 digit number |
| Replacement | `[IBAN]`, `[CARD *1234]`, `[TCKN]`, `[PHONE]` | `[MASKED]` |
| Number glued to a letter | masked | masked, except next to `a-f`/`A-F` (digests, ids) |
| Secrets | by key name | keys outside the contract are dropped; Bearer, JWT, `sk-` in values |

So the Collector over-masks (for example order numbers) and has one gap: a number written directly
after or before a hex letter, such as `card4111111111111111`. Free text without whitespace in an
allowed field cannot be recognised. Both sides are tested on the same samples in
`tests/test_collector_masking.py`.
