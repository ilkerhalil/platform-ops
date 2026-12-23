# platform-ops

Shared contracts, deployment files, the OTel Collector and the local environment of the agent
platform. `CONTRACTS.md` says how the repos fit together.

```
contracts/    the platform-contracts package (its own tests)
otel/         collector.yaml (traces in, masked, to Langfuse) and platform-metrics.yaml
deploy/       Helm chart, deploy.sh, Langfuse values, alerts and dashboards
local/        docker compose with the whole platform, a k3s for the boxes, and the e2e run
tests/        tests of the files above, against real containers
```

The repos are checked out next to each other; the local environment and `deploy.sh` build and read
from `../agent-*`, `../platform-api` and `../evalkit`.

## Commands

```
make test           # contract tests, then Collector, alert and chart tests (Docker)
make test-cluster   # network rules in a throw-away k3s container
make lint
make e2e            # the platform on this machine and every end-to-end claim; make down
make e2e STEPS="4a 5"                      # only some claims
make up MONITORING=1 && make e2e MONITORING=1 smoke-monitoring
make up LANGFUSE=1 smoke-langfuse          # needs about 4 GB free beside k3s
make up MODEL=local                        # a small real model (Ollama) instead of the fake one
deploy/deploy.sh test|pilot                # see the header of the script
```

Local ports: platform-api 8401, agentgateway 8410, LiteLLM 4000, docket 8100, mock tools 8420,
model and trace stubs 8000, Collector 4317/4318, Prometheus 9090, Grafana 3001, Langfuse 3000
(login in `local/.state/`). Keys are generated into `local/.state/` on the first `make up` and
reused. `make down` removes the containers and data volumes.

## The end-to-end run

Real: platform-api and worker, runtime-controller and boxes (in the `platform-local-k3s`
container, with agent-runtime's manifests and box NetworkPolicy), agentgateway, policy-service,
LiteLLM, docket, the Collector. Stand-ins: the model (rule based, `local/stubs.py`), the
corporate OIDC, the tool backends (`catalog mock`) and Langfuse.

The packages go through `catalog eval`, `build` and `release`. **The eval evidence is not an
evaluation**: `local/rule_executor.py` answers from the expected values.

Another model server is a setting only: `VLLM_API_BASE`, `VLLM_API_KEY` and `VLLM_MODEL` (for a
company LiteLLM: `openai/<model>`), e.g. `VLLM_API_BASE=... VLLM_MODEL=... make e2e`.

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
