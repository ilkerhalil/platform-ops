#!/usr/bin/env bash
# Records Langfuse answers for the tests: real Collector config, the pinned Langfuse of
# local/compose.yaml. Needs Docker and about 3.5 GB of memory. Run it under the machine's
# heavy lock if there is one.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
state=$(mktemp -d)
compose=(docker compose -p trace-reader-rec -f "$here/compose.yaml")

token() { head -c "$1" /dev/urandom | od -An -tx1 | tr -d ' \n'; }
export STATE="$state" PUBLIC_KEY="pk-lf-$(token 16)" SECRET_KEY="sk-lf-$(token 16)"
export PASSWORD="$(token 16)" HEXKEY="$(token 32)"
export LANGFUSE_AUTH_HEADER="Basic $(printf '%s:%s' "$PUBLIC_KEY" "$SECRET_KEY" | base64 -w0)"

cleanup() {
  if [ "$1" != 0 ]; then
    "${compose[@]}" logs --tail 15 otel-collector | cut -c1-400
    "${compose[@]}" logs langfuse-web langfuse-worker | grep -iE "error|warn|otel" |
      grep -v NotFound | cut -c1-400 | tail -25
    "${compose[@]}" exec -T clickhouse clickhouse-client --user langfuse --password "$PASSWORD" -q \
      "select table, sum(rows) from system.parts where active and database = currentDatabase() group by table"
  fi
  "${compose[@]}" down --volumes >/dev/null 2>&1
  rm -rf "$state"
}
trap 'cleanup $?' EXIT
"${compose[@]}" up -d --wait --wait-timeout 600
docker run --rm --network trace-reader-rec_default --user "$(id -u):$(id -g)" --memory 128m \
  -e PUBLIC_KEY -e SECRET_KEY -v "$here/../..:/trace-reader" \
  python:3.12-slim@sha256:d348349087e79cfc52b4a3eda389c62ff9cee8f71f01cafb9e0f4e3e7eb70c14 \
  python -B /trace-reader/tests/recording/record.py
