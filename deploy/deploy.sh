#!/usr/bin/env bash
# Install or upgrade one environment (OPS-04): deploy/deploy.sh test|pilot
# Needs helm and kubectl for the target cluster, the sibling repos, the Secrets from the vault and
# deploy/images-<env>.yaml with the digests of our images:
#   services: {platform-api: {image: {repository: ..., digest: sha256:...}}, ...}
#   docketTag: 0.10.2@sha256:...
#   box: ...@sha256:...
#   controller: ...@sha256:...
set -euo pipefail
env=${1:?usage: deploy.sh test|pilot}
deploy=$(cd "$(dirname "$0")" && pwd)
ops=$deploy/.. siblings=$deploy/../..
images=$deploy/images-$env.yaml
[ -f "$images" ] || { echo "missing $images" >&2; exit 1; }
image() { sed -n "s/^$1: *//p" "$images"; }

apply() { kubectl apply -f -; }
for ns in platform agent-runs langfuse; do
  kubectl create namespace "$ns" --dry-run=client -o yaml | apply
done
kubectl label namespace agent-runs pod-security.kubernetes.io/enforce=restricted --overwrite

missing=0
for secret in platform-api platform-api-keys policy-service policy-service-token \
    docket-grant-public-keys agentgateway-keys litellm otel-collector platform-metrics \
    agent-registry; do
  kubectl -n platform get secret "$secret" > /dev/null 2>&1 || { echo "secret $secret" >&2; missing=1; }
done
kubectl -n langfuse get secret langfuse > /dev/null 2>&1 || { echo "secret langfuse/langfuse" >&2; missing=1; }
kubectl -n agent-runs get secret runtime-controller > /dev/null 2>&1 ||
  { echo "secret agent-runs/runtime-controller" >&2; missing=1; }
[ $missing = 0 ] || { echo "the Secrets above are missing: the vault creates them" >&2; exit 1; }

configmap() {
  name=$1; shift
  kubectl -n platform create configmap "$name" "$@" --dry-run=client -o yaml | apply
}
files=("$siblings/agent-gateway/tools/agentgateway.yaml" "$ops/otel/collector.yaml"
  "$ops/otel/platform-metrics.yaml")
configmap agentgateway-config --from-file=agentgateway.yaml="${files[0]}"
configmap collector-config --from-file=collector.yaml="${files[1]}"
configmap platform-metrics-config --from-file=platform-metrics.yaml="${files[2]}"
configmap policy-tools --from-file="$siblings/agent-catalog/tools"
hash=$(cat "${files[@]}" "$siblings"/agent-catalog/tools/*.yaml | sha256sum | cut -c1-16)

helm upgrade --install docket "$siblings/agent-registry/ops/k8s/helm/agent-registry" -n platform \
  -f "$deploy/docket-values.yaml" --set-string image.tag="$(image docketTag)"
helm upgrade --install platform "$deploy/helm/platform" -n platform \
  -f "$deploy/helm/platform/values-$env.yaml" -f "$images" --set configHash="$hash" --wait

helm upgrade --install langfuse langfuse --repo https://langfuse.github.io/langfuse-k8s \
  --version 1.5.41 -n langfuse --create-namespace -f "$deploy/langfuse/values.yaml"

# runtime-controller and the box NetworkPolicy come from agent-runtime, which still calls the two
# namespaces agent-boxes and agent-platform; the names of OPS-04 are put in here.
runtime() {
  sed -e 's/agent-boxes/agent-runs/g' -e 's/agent-platform/platform/g' \
    -e "s|image: agent-runtime-controller|image: $(image controller)|" \
    -e "s|value: agent-runtime-box|value: $(image box)|" "$siblings/agent-runtime/deploy/$1"
}
runtime namespace.yaml | apply
runtime networkpolicy.yaml | apply
runtime controller.yaml | apply
kubectl -n agent-runs set env deployment/runtime-controller CONTROLLER_NAMESPACE=agent-runs
