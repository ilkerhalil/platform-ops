# failure-clusters (OPS-11)

A weekly job that groups failed and badly rated runs by cause, so that a person sees kinds of
failure instead of hundreds of runs.

1. Input: `GET /v1/runs?status=failed` and `GET /v1/feedback?label=wrong` of the last 7 days, and for
   each run only its trace-reader digest.
2. A small model behind LiteLLM writes one sentence about the cause (structured output; the digest
   is untrusted and passed as data).
3. An embedding model turns the sentences into vectors; HDBSCAN clusters them.
4. Each cluster has an id, a name, the count of this window, 3 example runs and the first version it
   was seen in. A cluster keeps id, name and approval between weeks when its centre stays close
   (`CLUSTER_SIMILARITY`).

```sh
uv run failure-clusters run              # --days 7; prints the report
uv run failure-clusters show
uv run failure-clusters approve C1 --by <name> --catalog ../../agent-catalog
uv run failure-clusters compare --labels labels.jsonl
```

`run` exits 1 when a run could not be read or summarised; the report lists them under `skipped`.

## Approval

Nothing is produced until a person runs `approve`. It writes `approved/<id>-jira.txt`, a text to
paste into Jira (no issue is created), and `approved/<id>-<run>.patch`, the test candidate of
`catalog failure draft` (CAT-08). It needs the `catalog` command (`CATALOG_COMMAND`), and
`PLATFORM_API_URL`, `PLATFORM_API_TOKEN`, `CONTENT_URL`, `CONTENT_TOKEN` of the person, because the
content read is recorded under their name. The image does not contain `catalog`.

## Settings

| Variable | Meaning |
|---|---|
| `PLATFORM_API_URL`, `PLATFORM_API_TOKEN` | the token is also sent to trace-reader; with the role `content_reader` the digests are complete |
| `TRACE_READER_URL` | trace-reader |
| `LLM_BASE_URL`, `LLM_KEY` | LiteLLM |
| `SUMMARY_MODEL`, `EMBEDDING_MODEL` | model names; a new embedding model gives new cluster ids |
| `CLUSTER_STATE_DIR` | where `state.json` lives (default `state`) |
| `CLUSTER_MIN_SIZE` | smallest cluster, default 3 |
| `CLUSTER_SIMILARITY` | cosine similarity for "the same cluster", default 0.8; tune it to the embedding model |

## Comparison with hand labels

`labels.jsonl` has one `{"run_id", "label"}` per line. `compare` prints the adjusted Rand index of
the last run against it and a table of label by cluster. An unclustered run counts as a group of its
own.

**Open:** the acceptance "50 hand-labelled real failures compared and the result written down" is
not met. The tests use synthetic failures and a fake deterministic model; they show that the
machinery works, not that a real model names causes well.

A week with fewer than `CLUSTER_MIN_SIZE` runs of a kind leaves them unclustered.
