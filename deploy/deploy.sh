#!/usr/bin/env bash
# Install or upgrade one environment (OPS-04): deploy/deploy.sh test|pilot
# Needs helm and kubectl for the target cluster, the sibling repos, the Secrets from the vault, the
# model prices (modelPrices in helm/platform/values-<env>.yaml) and deploy/images-<env>.yaml with
# the digests of our images:
#   services: {platform-api: {image: {repository: ..., digest: sha256:...}}, ...}
#   docketTag: 0.10.2@sha256:...
#   box: ...@sha256:...
#   controller: ...@sha256:...
#   auditJobs: ...@sha256:...
#   failureClusters: ...@sha256:...    # optional; needs the Secret failure-clusters and the lines
#                                      # summaryModel: and embeddingModel: in the same file
set -euo pipefail
env=${1:?usage: deploy.sh test|pilot}
deploy=$(cd "$(dirname "$0")" && pwd)
ops=$deploy/.. siblings=$deploy/../..
images=$deploy/images-$env.yaml
[ -f "$images" ] || { echo "missing $images" >&2; exit 1; }
image() { sed -n "s/^$1: *//p" "$images"; }
# One line, modelPrices: '{...}'. No default: with a price of 0 no budget would ever apply.
prices=$(sed -n "s/^modelPrices: *'\(.*\)' *$/\1/p" "$deploy/helm/platform/values-$env.yaml")
[ -n "$prices" ] || { echo "set modelPrices in helm/platform/values-$env.yaml" >&2; exit 1; }
# Fails here, before anything is changed, when a price is missing or not above 0.
helm template platform "$deploy/helm/platform" -f "$deploy/helm/platform/values-$env.yaml" \
  -f "$images" > /dev/null

apply() { kubectl apply -f -; }
for ns in platform agent-runs langfuse; do
  kubectl create namespace "$ns" --dry-run=client -o yaml | apply
done
kubectl label namespace agent-runs pod-security.kubernetes.io/enforce=restricted --overwrite

missing=0
for secret in platform-api platform-api-keys policy-service policy-service-token \
    docket-grant-public-keys agentgateway-keys agentgateway-env litellm otel-collector platform-metrics \
    agent-registry content-store content-store-s3 content-store-keys policy-bundler \
    policy-bundler-keys policy-bundle-public-key tool-servers peer-server package-store trace-reader \
    audit-jobs-keys audit-archive; do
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
configmap opa-config --from-file=opa.yaml="$siblings/agent-gateway/tools/opa.yaml"
files+=("$siblings/agent-gateway/tools/opa.yaml")
hash=$(cat "${files[@]}" "$siblings"/agent-catalog/tools/*.yaml | sha256sum | cut -c1-16)

helm upgrade --install docket "$siblings/agent-registry/ops/k8s/helm/agent-registry" -n platform \
  -f "$deploy/docket-values.yaml" --set-string image.tag="$(image docketTag)"
# docket's chart cannot mount a file, so the callers catalogue is added to its Deployment.
configmap docket-callers --from-file=callers.yaml="$deploy/callers.yaml"
kubectl -n platform patch deployment docket-registry --patch "$(cat <<PATCH
spec:
  template:
    metadata:
      annotations: {platform/callers-hash: "$(sha256sum "$deploy/callers.yaml" | cut -c1-16)"}
    spec:
      volumes: [{name: callers, configMap: {name: docket-callers}}]
      containers:
        - name: registry
          volumeMounts:
            - {name: callers, mountPath: /app/catalogs/callers.yaml, subPath: callers.yaml}
PATCH
)"
helm upgrade --install platform "$deploy/helm/platform" -n platform \
  -f "$deploy/helm/platform/values-$env.yaml" -f "$images" --set configHash="$hash" --wait

helm upgrade --install langfuse langfuse --repo https://langfuse.github.io/langfuse-k8s \
  --version 1.5.41 -n langfuse --create-namespace -f "$deploy/langfuse/values.yaml"

# runtime-controller and the box NetworkPolicy come from agent-runtime; only the images are set.
runtime() {
  sed -e "/name: CONTROLLER_MODEL_PRICES/{n;s|value: .*|value: '$prices'|}" \
    -e "s|image: agent-runtime-controller|image: $(image controller)|" \
    -e "s|value: agent-runtime-box|value: $(image box)|" "$siblings/agent-runtime/deploy/$1"
}
runtime namespace.yaml | apply
runtime networkpolicy.yaml | apply
runtime controller.yaml | apply

# The daily audit jobs (OPS-12) with what the drift check compares against, and the weekly
# failure clusters (OPS-11) when their image is named.
configmap audit-expected --from-file=manifests.yaml=<("$deploy/render.sh" "$env") \
  --from-file=images.yaml="$images"
"$deploy/render.sh" "$env" jobs | apply
