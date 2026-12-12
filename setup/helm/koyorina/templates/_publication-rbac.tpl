{{- define "koyorina.publicationRbac" -}}
apiVersion: v1
kind: ServiceAccount
metadata: {name: publication-controller, namespace: {{ .Release.Name }}-build}
automountServiceAccountToken: false
---
apiVersion: rbac.authorization.k8s.io/v1
kind: ClusterRole
metadata: {name: {{ .Release.Name }}-publication-storage-reader}
rules:
  - apiGroups: [""]
    resources: [services]
    verbs: [get]
  - apiGroups: [storage.k8s.io]
    resources: [storageclasses]
    verbs: [get]
---
apiVersion: rbac.authorization.k8s.io/v1
kind: ClusterRoleBinding
metadata: {name: {{ .Release.Name }}-publication-storage-reader}
roleRef: {apiGroup: rbac.authorization.k8s.io, kind: ClusterRole, name: {{ .Release.Name }}-publication-storage-reader}
subjects: [{kind: ServiceAccount, name: publication-controller, namespace: {{ .Release.Name }}-build}]
---
{{- range $ns := list "build" "published" }}
apiVersion: rbac.authorization.k8s.io/v1
kind: Role
metadata: {name: publication-controller, namespace: {{ $.Release.Name }}-{{ $ns }}}
rules:
  {{- if eq $ns "published" }}
  - apiGroups: [""]
    resources: [serviceaccounts]
    verbs: [create, patch]
  - apiGroups: ["networking.k8s.io"]
    resources: [networkpolicies]
    verbs: [get, create, patch, delete]
  {{- end }}
  - apiGroups: [""]
    resources: [configmaps, secrets, services, persistentvolumeclaims]
    verbs: [get, list, create, patch, delete]
  - apiGroups: [""]
    resources: [pods, pods/log]
    verbs: [get, list]
  - apiGroups: [apps]
    resources: [deployments]
    verbs: [get, list, create, patch, delete]
  - apiGroups: [apps]
    resources: [daemonsets]
    resourceNames: [registry-node]
    verbs: [get]
  - apiGroups: [coordination.k8s.io]
    resources: [leases]
    verbs: [get, list]
  - apiGroups: [batch]
    resources: [jobs]
    verbs: [get, list, create, patch, delete]
---
apiVersion: rbac.authorization.k8s.io/v1
kind: RoleBinding
metadata: {name: publication-controller, namespace: {{ $.Release.Name }}-{{ $ns }}}
roleRef: {apiGroup: rbac.authorization.k8s.io, kind: Role, name: publication-controller}
subjects: [{kind: ServiceAccount, name: publication-controller, namespace: {{ $.Release.Name }}-build}]
---
{{- end }}
apiVersion: v1
kind: ServiceAccount
metadata: {name: publication-puller, namespace: {{ .Release.Name }}-build}
automountServiceAccountToken: false
---
apiVersion: rbac.authorization.k8s.io/v1
kind: Role
metadata: {name: publication-wif, namespace: {{ .Release.Name }}-build}
rules:
  - apiGroups: [""]
    resources: [serviceaccounts/token]
    resourceNames: [publication-controller, publication-puller]
    verbs: [create]
---
apiVersion: rbac.authorization.k8s.io/v1
kind: RoleBinding
metadata: {name: publication-wif, namespace: {{ .Release.Name }}-build}
roleRef: {apiGroup: rbac.authorization.k8s.io, kind: Role, name: publication-wif}
subjects: [{kind: ServiceAccount, name: publication-controller, namespace: {{ .Release.Name }}-build}]
{{- end }}
