{{/*
Kubernetesのnamespace・Deployment名等の接頭辞。Helmのリリース名がそのまま
「以前のAPP_NAME」の役割を果たす（変数を別途持たない）。
*/}}
{{- define "koyorina.name" -}}
{{ .Release.Name }}
{{- end -}}

{{- define "koyorina.commonLabels" -}}
app.kubernetes.io/part-of: {{ .Release.Name }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
{{- end -}}

{{/* An individual tag overrides the common tag. Empty tags use the pinned digest. */}}
{{- define "koyorina.image" -}}
{{- $root := index . 0 -}}
{{- $key := index . 1 -}}
{{- $settings := index $root.Values.images $key -}}
{{- $suffix := index (dict "app" "" "agent" "-agent" "previewRuntime" "-preview-runtime") $key -}}
{{- $repository := printf "%s/%s%s" $root.Values.registry $root.Release.Name $suffix -}}
{{- $tag := default $root.Values.imageTag $settings.tag -}}
{{- if $tag -}}
  {{- if not (regexMatch "^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$" (toString $tag)) -}}{{ fail "invalid image tag" }}{{- end -}}
  {{- printf "%s:%s" $repository (toString $tag) -}}
{{- else -}}
  {{- if not (regexMatch "^sha256:[0-9a-f]{64}$" (default "" $settings.digest)) -}}{{ fail (printf "images.%s requires a tag or sha256 digest" $key) }}{{- end -}}
  {{- printf "%s@%s" $repository $settings.digest -}}
{{- end -}}
{{- end -}}
