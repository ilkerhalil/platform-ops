# platform-ops

Shared contracts, deployment files, the OTel Collector and the local environment of the agent
platform. `CONTRACTS.md` says how the repos fit together.

```
contracts/    the platform-contracts package (its own tests)
otel/         collector.yaml (traces in, masked, to Elasticsearch), platform-metrics.yaml and the
              two files that add Dynatrace
deploy/       Helm chart, deploy.sh, Elasticsearch setup, alerts and dashboards
local/        docker compose with the whole platform, a k3s for the boxes, and the e2e run
content-store/   model and tool call content, masked, encrypted, stored once; box client
policy-bundler/  docket's rules into one signed OPA bundle
audit-jobs/      daily drift check and docket audit archive
trace-reader/    digest of one run from its trace: HTTP, MCP and the command `iz`
failure-clusters/ weekly clusters of failed runs, approved by a person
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
make up ELASTIC=1 publish smoke-elastic    # with trace-reader on 8405; needs about 2.5 GB beside k3s
make up MODEL=local                        # a small real model (Ollama) instead of the fake one
deploy/deploy.sh test|pilot                # see the header of the script
deploy/render.sh test|pilot                # the manifests as Git says they run (drift check)
```

Local ports: platform-api 8401, agentgateway 8410, LiteLLM 4000, docket 8100, mock tools 8420,
model and trace stubs 8000, Collector 4317/4318, Prometheus 9090, Grafana 3001, Elasticsearch 9200, Kibana 5601
content-store 8404 (logins in `local/.state/`). Keys are generated into `local/.state/` on the first `make up` and
reused. `make down` removes the containers and data volumes.

## The end-to-end run

Real: platform-api and worker, runtime-controller and boxes (in the `platform-local-k3s`
container, with agent-runtime's manifests and box NetworkPolicy), agentgateway, policy-service with
OPA, policy-bundler, content-store on MinIO, the Jira/GitHub and peer tool servers, a Git server with
agent-runtime's `pre-receive` hook, LiteLLM, docket, the Collector. Stand-ins: the model (rule
based) and the corporate OIDC, Jira and GitHub behind the tool server (all `local/stubs.py`), the
other tool backends (`catalog mock`) and, without `ELASTIC=1`, Elasticsearch.

`local/agents/` holds agents that exist only here (`ticket-helper` for Jira and GitHub,
`repo-writer` for the code workspace, `front-desk` asking `statement-helper`), `local/flows/` one flow and `local/webhooks.yaml` one route.
Approvals expire after 60 seconds here (`APPROVAL_TTL_SECONDS`).

The packages go through `catalog eval`, `build` and `release`. **The eval evidence is not an
evaluation**: `local/rule_executor.py` answers from the expected values.

A new release opens a few seconds after `make publish` returns, when OPA has pulled the new
bundle; until then the gateway refuses (`tool_not_approved`). `local/e2e.py` waits for that.

Another model server is a setting only: `VLLM_API_BASE`, `VLLM_API_KEY` and `VLLM_MODEL` (for a
company LiteLLM: `openai/<model>`), e.g. `VLLM_API_BASE=... VLLM_MODEL=... make e2e`.

## Deployment

What the chart cannot know, it refuses to guess; set it in `deploy/helm/platform/values-<env>.yaml`:

- `modelPrices: '{"<model>": [input, output]}'`, USD per million tokens. No default: a run at
  price 0 would never reach its budget, so the release fails without it or with a 0.
- Addresses: `GIT_HOST`, `TOOLS_JIRA_URL`, `TOOLS_GITHUB_URL`, `CONTENT_S3_ENDPOINT`,
  `CONTENT_ACTIVE_KEY`, the OIDC and vLLM addresses; `webhooks` and `flows` as needed.
- From the infrastructure team: a storage class with `ReadWriteMany` (package store), an S3 bucket,
  and a Git server that runs `agent-runtime/deploy/git/pre-receive` and accepts `agent-box`.
- Secrets from the vault: the names are listed in `deploy.sh`.

The package store (nginx on a shared volume) answers GET to the pods its NetworkPolicy lets in;
PUT needs the `PACKAGE_STORE_TOKEN` of the Secret `package-store`. policy-bundler writes the
volume itself. `tool-servers` runs as one replica.

`deploy.sh` also applies the daily audit jobs (they need the claim `agent-catalog-checkout` and the
Secrets `audit-jobs-keys` and `audit-archive`) and, when `images-<env>.yaml` names
`failureClusters`, `summaryModel` and `embeddingModel`, the weekly failure clusters. trace-reader
gets a route for people only when `ingress.traceHost` is set.

### A new calling agent

An agent that calls other agents (`agent.peer_call`) needs an entry `agent:<name>` in docket's
callers catalogue, `deploy/callers.yaml` (locally `local/callers.yaml`), and in the callee's
`allowed_callers`. Without the entry docket refuses the callee's release.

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
