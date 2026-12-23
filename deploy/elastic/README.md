# Traces in Elasticsearch and Kibana (OPS-05, OPS-06)

For an existing, self-managed Elasticsearch and Kibana, 8.16 or later (tried with 9.4.6), free
Basic licence. Prompts and answers are not sent there: they stay in the content store.

## 1. Once, by an administrator of the cluster

```sh
export ELASTIC_URL=https://elastic.example.internal:9200 KIBANA_URL=https://kibana.example.internal
export ELASTIC_ADMIN_AUTHORIZATION="ApiKey ..."          # or "Basic ..."
export ELASTIC_TRACES_INDEX=traces-agents.otel-pilot     # one data stream per environment
export ELASTIC_RETENTION_DAYS=30                         # ELASTIC_CA_FILE=... for an internal CA
python3 deploy/elastic/setup.py
```

It creates, and may be run again (for another retention):

| | |
|---|---|
| ILM policy `agent-traces` | daily rollover, deleted after the retention |
| index template `agent-traces-<stream>` | Elasticsearch's `traces-otel@template` plus that policy, for this stream only |
| role `agent-trace-writer` | `create_doc`, `auto_configure` on the stream (Collector) |
| role `agent-trace-reader` | `read` on the stream (trace-reader) |
| role `agent-trace-viewer` | people: read the stream, Discover and dashboards in the default space |
| Kibana | data view "Agent traces", search and dashboard "Failed agent runs" |

The policy name is shared: environments on one cluster get the retention of the last run. After an
Elasticsearch upgrade run it again, so that the template follows the built-in one.

## 2. Keys and Secrets

One API key per role, limited to it (Kibana Dev Tools), then into the vault:

```
POST /_security/api_key
{"name": "agent-collector-pilot",
 "role_descriptors": {"w": {"indices": [{"names": ["traces-agents.otel-pilot"],
                                         "privileges": ["create_doc", "auto_configure"]}]}}}
```

The same for `agent-reader-pilot` with `["read"]`. The header value is `ApiKey <encoded>`.

| Secret in `platform` | Keys |
|---|---|
| `otel-collector` | `ELASTIC_AUTHORIZATION`, `ELASTIC_CA_FILE=/elastic-ca/ca.crt` if internal CA, `DYNATRACE_AUTHORIZATION` |
| `trace-reader` | `TRACE_ELASTIC_AUTHORIZATION`, `TRACE_ELASTIC_CA_FILE=/elastic-ca/ca.crt` if internal CA |
| `elastic-ca` (only with an internal CA) | `ca.crt` |
| `platform-metrics` | `DYNATRACE_AUTHORIZATION`, beside the database user |

Addresses and stream names are in `../helm/platform/values-<env>.yaml` (`ELASTIC_URL`,
`ELASTIC_TRACES_INDEX`, `TRACE_ELASTIC_URL`, `TRACE_ELASTIC_INDEX`): the two names must be equal,
and must start with `traces-` and contain `.otel-`, as the built-in mappings require.

The Collector has no cluster privilege, so it logs once at start that it could not read the
Elasticsearch version (403). Sending does not need it.

## Failed runs of one agent version

Dashboards, "Failed agent runs" (click 1); in the table click the agent (2) and the version (3).
The list below then holds its failed runs, with run id, `error.type` and `trace_id`. For the steps
of one run: `iz goster <run_id>` (trace-reader).

A link to one trace, for `TRACE_URL` of agent-console and `EVAL_TRACE_URL` of agent-catalog:

```
https://<kibana>/app/discover#/?_g=(time:(from:now-30d,to:now))&_a=(index:agent-traces,query:(language:kuery,query:'trace_id:{trace_id}'))
```

## Dynatrace (optional)

Set `dynatrace.endpoint` in the values and `DYNATRACE_AUTHORIZATION` in the two Secrets; empty
address: nothing is sent. OTLP over HTTP only.

| Sent | |
|---|---|
| spans (`otel/dynatrace.yaml`) | name, time, duration, status, agent, version, tool, model, tenant, env, run id, policy decision, `error.type`; no content address, user hash, tokens or cost |
| span counts and durations | delta temporality, which Dynatrace requires for counters and histograms |
| run, queue, cost and budget gauges (`otel/dynatrace-metrics.yaml`) | the numbers Prometheus gets |

Needed there: a token that may ingest traces and metrics (SaaS access token:
`openTelemetryTrace.ingest`, `metrics.ingest`, header `Api-Token ...`; platform token:
`openpipeline:traces:ingest`, `openpipeline:metrics:ingest`, header `Bearer ...`), "Advanced OTLP
metric dimensions" for histograms, and egress from the Collectors to the address. Alerts and
dashboards in Dynatrace are made there; the Prometheus rules in `../monitoring` stay as they are.

## Network

The chart restricts incoming traffic only. If the cluster also restricts outgoing traffic, allow
`otel-collector` to Elasticsearch and Dynatrace, `platform-metrics` to Dynatrace and `trace-reader`
to Elasticsearch.
