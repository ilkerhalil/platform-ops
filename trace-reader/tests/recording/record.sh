#!/usr/bin/env bash
# Records Elasticsearch answers for the tests: real Collector config, the pinned Elasticsearch of
# local/compose.yaml. Needs Docker and about 1.5 GB of memory. Run it under the machine's heavy
# lock if there is one.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
compose=(docker compose -p trace-reader-rec -f "$here/compose.yaml")

export PASSWORD="$(head -c 16 /dev/urandom | od -An -tx1 | tr -d ' \n')"
export ADMIN_AUTHORIZATION="Basic $(printf 'elastic:%s' "$PASSWORD" | base64 -w0)"

cleanup() {
  if [ "$1" != 0 ]; then
    "${compose[@]}" logs --tail 15 | cut -c1-400
  fi
  "${compose[@]}" down --volumes >/dev/null 2>&1
}
trap 'cleanup $?' EXIT
"${compose[@]}" up -d --wait --wait-timeout 600
run=(docker run --rm --network trace-reader-rec_default --user "$(id -u):$(id -g)" --memory 128m
  -e ELASTIC_ADMIN_AUTHORIZATION="$ADMIN_AUTHORIZATION" -e ELASTIC_URL=http://elasticsearch:9200
  -v "$here/../..:/trace-reader" -v "$here/../../../deploy/elastic:/elastic:ro"
  python:3.12-slim@sha256:d348349087e79cfc52b4a3eda389c62ff9cee8f71f01cafb9e0f4e3e7eb70c14)
# The same index template and data stream as a real installation.
"${run[@]}" python -B /elastic/setup.py
"${run[@]}" python -B /trace-reader/tests/recording/record.py
