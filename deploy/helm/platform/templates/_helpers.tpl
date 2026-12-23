{{- define "platform.env" -}}
{{- with .secret }}
envFrom:
  - secretRef: {name: {{ . }}}
{{- end }}
env:
  {{- range $key, $value := .env }}
  - {name: {{ $key }}, value: {{ required (printf "set env %s for this environment" $key) $value | quote }}}
  {{- else }} []
  {{- end }}
{{- end }}

{{- define "platform.security" -}}
securityContext:
  allowPrivilegeEscalation: false
  readOnlyRootFilesystem: true
  capabilities: {drop: [ALL]}
{{- end }}

{{- define "platform.mounts" -}}
volumeMounts:
  - {name: tmp, mountPath: /tmp}
  {{- range $path, $source := . }}
  - {name: {{ $path | trimPrefix "/" | replace "/" "-" | replace "." "-" }}, mountPath: {{ $path }}, readOnly: {{ not $source.writable }}}
  {{- end }}
{{- end }}

{{- define "platform.ingressPolicy" -}}
{{- $s := .service -}}
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: {{ .name }}
spec:
  podSelector:
    matchLabels: {{ toJson .selector }}
  policyTypes: [Ingress]
  {{- if $s.fromAnywhere }}
  ingress:
    - ports:
        {{- range $s.ports }}
        - {protocol: TCP, port: {{ . }}}
        {{- end }}
  {{- else if or $s.from $s.fromBoxes $s.fromController $s.fromIngress $s.fromMonitoring $s.metricsPort }}
  ingress:
    {{- if or $s.from $s.fromBoxes $s.fromController $s.fromIngress }}
    - from:
        {{- range $s.from }}
        {{- if hasKey $.root.Values.external . }}
        - podSelector: {matchLabels: {{ toJson (index $.root.Values.external .).selector }}}
        {{- else }}
        - podSelector: {matchLabels: {app.kubernetes.io/name: {{ . }}}}
        {{- end }}
        {{- end }}
        {{- if $s.fromBoxes }}
        - namespaceSelector: {matchLabels: {kubernetes.io/metadata.name: {{ $.root.Values.boxNamespace }}}}
        {{- end }}
        {{- if $s.fromController }}
        - namespaceSelector: {matchLabels: {kubernetes.io/metadata.name: {{ $.root.Values.boxNamespace }}}}
          podSelector: {matchLabels: {app: runtime-controller}}
        {{- end }}
        {{- if $s.fromIngress }}
        - namespaceSelector: {matchLabels: {kubernetes.io/metadata.name: {{ $.root.Values.ingressNamespace }}}}
        {{- end }}
      ports:
        {{- range $s.ports }}
        - {protocol: TCP, port: {{ . }}}
        {{- end }}
    {{- end }}
    {{- with $s.internal }}
    - from:
        {{- range .from }}
        - podSelector: {matchLabels: {app.kubernetes.io/name: {{ . }}}}
        {{- end }}
      ports:
        - {protocol: TCP, port: {{ .port }}}
    {{- end }}
    {{- if or $s.metricsPort $s.fromMonitoring }}
    - from:
        - namespaceSelector: {matchLabels: {kubernetes.io/metadata.name: {{ $.root.Values.monitoringNamespace }}}}
      ports:
        {{- with $s.metricsPort }}
        - {protocol: TCP, port: {{ . }}}
        {{- end }}
        {{- if $s.fromMonitoring }}
        {{- range $s.ports }}
        - {protocol: TCP, port: {{ . }}}
        {{- end }}
        {{- end }}
    {{- end }}
  {{- end }}
{{- end }}
