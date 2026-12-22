# Langfuse (OPS-06)

Install: `helm upgrade --install langfuse langfuse --repo https://langfuse.github.io/langfuse-k8s
--version 1.5.41 -n langfuse -f values.yaml`. The Collector sends to `langfuse-web.langfuse:3000`
with the project's API key in the Secret `otel-collector` (`LANGFUSE_AUTH_HEADER`, Basic).

## Mapping

| Trace attribute | In Langfuse |
|---|---|
| `gen_ai.conversation.id` | session |
| `gen_ai.agent.name`, `gen_ai.agent.version` | trace metadata `agent_name`, `agent_version` (filterable) |

## Set up by hand

- One project per team, each with its own API key.
- Retention: the period is set by compliance. Per-project retention in the UI may need an
  Enterprise license on a self-hosted install; check before the pilot, otherwise use a ClickHouse
  TTL.

## Trial (local, 22.12.2026, Langfuse 3.227.1, synthetic trace)

- The three steps appear in the right order with their durations (2.0 s, 1.2 s, 0.3 s), token
  counts and model; a fake TCKN arrives masked and message content does not arrive.
- Traces can be filtered by `agent_version`. The "failed runs of one version in 3 clicks" test
  in the UI is still open: it needs the pilot agent and a user.

## Keep or remove

Provisional: **keep**. Ingestion, masking, ordering and filtering work and we do not have to write
a trace screen. Confirm after the pilot's 3-click test; the cost to weigh is ClickHouse, Redis and
object storage to operate.
