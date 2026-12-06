{{- $fallback := env "ATLANTIS_NODE_FALLBACK_DNS" -}}
{{- if not (regexMatch "^[0-9]{1,3}(\\.[0-9]{1,3}){3}$" $fallback) -}}
{{- fail "ATLANTIS_NODE_FALLBACK_DNS must be an IPv4 address; use the Atlantis resolver runbook" -}}
{{- end -}}
---
apiVersion: v1alpha1
kind: ResolverConfig
nameservers:
  - address: 10.140.250.53
  - address: {{ $fallback | quote }}
searchDomains:
  disableDefault: true
hostDNS:
  enabled: true
  forwardKubeDNSToHost: false
  resolveMemberNames: true
