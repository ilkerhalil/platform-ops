#!/bin/sh
# The workloads as Git says they run, the input of the drift check: deploy/render.sh test|pilot
# The same files and substitutions as deploy.sh; needs helm, no cluster.
# `deploy/render.sh <env> jobs` prints only the CronJobs.
set -eu
env=${1:?usage: render.sh test|pilot}
deploy=$(cd "$(dirname "$0")" && pwd)
ops=$deploy/.. siblings=$deploy/../..
images=$deploy/images-$env.yaml
[ -f "$images" ] || { echo "missing $images" >&2; exit 1; }
image() { sed -n "s/^$1: *//p" "$images"; }

jobs() {
  sed "s|image: IMAGE|image: $(image auditJobs)|" "$ops/audit-jobs/cronjobs.yaml"
  [ -n "$(image failureClusters)" ] || return 0
  summary=$(image summaryModel) embedding=$(image embeddingModel)
  [ -n "$summary" ] && [ -n "$embedding" ] ||
    { echo "set summaryModel and embeddingModel in $images" >&2; exit 1; }
  echo ---
  sed -e "s|image: IMAGE|image: $(image failureClusters)|" \
    -e "s|SUMMARY_MODEL, value: SET_ME|SUMMARY_MODEL, value: \"$summary\"|" \
    -e "s|EMBEDDING_MODEL, value: SET_ME|EMBEDDING_MODEL, value: \"$embedding\"|" \
    "$ops/failure-clusters/cronjobs.yaml"
}
if [ "${2:-}" = jobs ]; then jobs; exit; fi
prices=$(sed -n "s/^modelPrices: *'\(.*\)' *$/\1/p" "$deploy/helm/platform/values-$env.yaml")
[ -n "$prices" ] || { echo "set modelPrices in helm/platform/values-$env.yaml" >&2; exit 1; }

helm template docket "$siblings/agent-registry/ops/k8s/helm/agent-registry" -n platform \
  -f "$deploy/docket-values.yaml" --set-string image.tag="$(image docketTag)" \
  --set registry.callers.configMap=docket-callers \
  --set-string "registry.podAnnotations.platform/callers-hash=$(sha256sum "$deploy/callers.yaml" | cut -c1-16)"
echo ---
helm template platform "$deploy/helm/platform" -n platform \
  -f "$deploy/helm/platform/values-$env.yaml" -f "$images"
echo ---
sed -e "/name: CONTROLLER_MODEL_PRICES/{n;s|value: .*|value: '$prices'|}" \
  -e "s|image: agent-runtime-controller|image: $(image controller)|" \
  -e "s|value: agent-runtime-box|value: $(image box)|" \
  "$siblings/agent-runtime/deploy/controller.yaml"
echo ---
jobs
