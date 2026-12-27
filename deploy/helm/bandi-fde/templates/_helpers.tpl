{{- define "bandi-fde.fullname" -}}
{{- printf "%s" .Release.Name | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{- define "bandi-fde.labels" -}}
app.kubernetes.io/part-of: bandi-fde
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
{{- end -}}

{{- define "bandi-fde.claimName" -}}
{{- if .Values.storage.existingClaim -}}
{{ .Values.storage.existingClaim }}
{{- else -}}
{{ include "bandi-fde.fullname" . }}-data
{{- end -}}
{{- end -}}

{{- define "bandi-fde.backupClaimName" -}}
{{- if .Values.backupStorage.existingClaim -}}
{{ .Values.backupStorage.existingClaim }}
{{- else -}}
{{ include "bandi-fde.fullname" . }}-backups
{{- end -}}
{{- end -}}
