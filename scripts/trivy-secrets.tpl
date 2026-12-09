{{- range . }}
{{- $target := .Target }}
{{- range .Secrets }}
{{ printf "%s:%d %s %s\n" $target .StartLine .RuleID .Severity }}
{{- end }}
{{- end }}
