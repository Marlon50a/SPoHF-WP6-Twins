{{/*
Renders the Job that provisions one twin's database on the shared TimescaleDB
instance.

A plain Job, NOT a Helm/ArgoCD hook (issue 062). As a PreSync hook it wedged
ArgoCD's sync twice: blue for four days (Nov 2026) and red for hours on
2026-12-07, when ArgoCD v3.3.7 marked the hook it had just created "Pending
deletion", the Job vanished within seconds, and the operation waited forever
for its completion. ArgoCD's own install hit the same class of bug with a
self-deleting hook Job (platform repo, k8s/gitops/platform/argocd-self.yaml).
A plain Job has no hook state machine to lose track of:

  - Ordering comes from a negative sync wave: ArgoCD waits for the Job to be
    Healthy (= Succeeded) before it applies the dashboard in wave 0. The
    dashboard can't go Healthy until its database exists, so this must run
    first. It also waits for TimescaleDB itself via pg_isready.
  - The name carries a hash of the Job spec. A Job's pod template is immutable,
    so an unchanged name with a changed spec would fail to apply; a new name
    makes it a new Job that runs once, and `prune` removes the old one. The
    spec holds nothing ImageUpdater touches (the image is tsdbBootstrap's, not
    the dashboard's), so a release does not re-run it. Once the database exists
    it is a no-op anyway; schema DDL is the app's job at startup.
  - No ttlSecondsAfterFinished: a Job that Kubernetes deletes on its own is
    exactly what confuses ArgoCD, and here it would also show as OutOfSync.

Ownership split: the shared chart (helm/shared) owns the TimescaleDB *instance*;
each twin owns the *database* it writes to. So this Job lives in the twin chart
and only materialises in that twin's ArgoCD Application.

Params (dict):
  root      the root context ($)
  twin      twin key, e.g. "red" / "blue" — names the Job
  database  database to create
  role      optional login role to own the database. Omit and the database is
            owned by the postgres superuser, which is where blue still is —
            see issues/045-blue-connects-as-postgres-superuser.md.
  roleSecret / roleSecretKey  where the role's password lives (required with `role`)
*/}}
{{- define "wp6-data.tsdbBootstrapJob" -}}
{{- $root := .root -}}
{{- $base := printf "%s-%s-tsdb-bootstrap" $root.Chart.Name .twin -}}
{{- $spec := include "wp6-data.tsdbBootstrapJobSpec" . -}}
apiVersion: batch/v1
kind: Job
metadata:
  name: {{ $base }}-{{ $spec | sha256sum | trunc 8 }}
  labels:
    app.kubernetes.io/name: {{ $base }}
  annotations:
    "argocd.argoproj.io/sync-wave": "-1"
spec:
{{ $spec | indent 2 }}
{{- end -}}

{{/* The Job's spec, rendered once so its hash can name the Job. */}}
{{- define "wp6-data.tsdbBootstrapJobSpec" -}}
{{- $root := .root -}}
{{- $sharedSecret := $root.Values.secrets.existingSecret | default (printf "%s-secrets" $root.Chart.Name) -}}
{{- $image := $root.Values.tsdbBootstrap.image | default $root.Values.tsdbBootstrap.defaultImage -}}
backoffLimit: 4
template:
  metadata:
    labels:
      app.kubernetes.io/name: {{ $root.Chart.Name }}-{{ .twin }}-tsdb-bootstrap
  spec:
    restartPolicy: OnFailure
    containers:
      - name: bootstrap
        image: {{ $image | quote }}
        env:
          - name: PGHOST
            value: {{ $root.Values.tsdbBootstrap.tsdbHost | quote }}
          - name: PGPORT
            value: {{ $root.Values.tsdbBootstrap.tsdbPort | quote }}
          - name: PGUSER
            value: "postgres"
          - name: PGPASSWORD
            valueFrom:
              secretKeyRef:
                name: {{ $sharedSecret }}
                key: tsdb-password
          {{- if .role }}
          - name: ROLE_PASS
            valueFrom:
              secretKeyRef:
                name: {{ .roleSecret }}
                key: {{ .roleSecretKey }}
          {{- end }}
        command:
          - /bin/sh
          - -c
          - |
            set -e
            echo "waiting for postgres at $PGHOST:$PGPORT..."
            until pg_isready -h "$PGHOST" -p "$PGPORT" -U postgres -d postgres -t 5; do
              sleep 2
            done
            echo "postgres is ready; bootstrapping {{ .database }}"
            psql -d postgres -v ON_ERROR_STOP=1 {{ if .role }}-v role_pass="$ROLE_PASS" {{ end }}<<'SQL'
            {{- if .role }}
            SELECT format('CREATE ROLE {{ .role }} WITH LOGIN PASSWORD %L', :'role_pass')
            WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = '{{ .role }}')\gexec

            SELECT 'CREATE DATABASE {{ .database }} OWNER {{ .role }}'
            WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = '{{ .database }}')\gexec
            {{- else }}
            SELECT 'CREATE DATABASE {{ .database }}'
            WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = '{{ .database }}')\gexec
            {{- end }}
            SQL
            # A database created from template1 inherits timescaledb on this
            # image, but say so explicitly rather than relying on that.
            psql -d {{ .database }} -v ON_ERROR_STOP=1 -c "CREATE EXTENSION IF NOT EXISTS timescaledb"
            echo "bootstrap complete"
{{- end -}}
