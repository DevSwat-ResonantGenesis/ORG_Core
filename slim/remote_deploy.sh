#!/usr/bin/env bash
# Runs on the server (started detached by deploy.sh so a dropped SSH session doesn't kill the build).
set -euo pipefail
cd /home/deploy/RG_core/slim
dc() { docker compose --env-file ../.env.production "$@"; }
dc up -d --build "$@"
bootstrap() {
  for i in $(seq 1 12); do
    dc exec -T "$1" python - "${@:2}" < bootstrap_schema.py && return 0
    echo "  $1 not ready, retrying ($i)"; sleep 5
  done
  echo "  $1: schema bootstrap FAILED"; return 1
}
echo "== schema"
# Owners of shared tables first (auth: users/organizations, billing: subscriptions/usage_records),
# so a shared table is always created with its owner's columns.
bootstrap auth_service app.db app.db app.models app.audit
bootstrap billing_service app.db app.db app.models
bootstrap user_service app.db app.db app.models
bootstrap chat_service app.db app.db app.models
bootstrap memory_service app.db app.db app.models app.vault_routes app.memory_caretaker app.memory_pieces app.keychain_routes
bootstrap notification_service app.db app.models app.models
bootstrap agent_engine_service app.db app.db app.models app.models_autonomy app.models_schedule app.agent_resources app.temporal_planner app.dsid_identity
echo "== schema check"
for l in "auth_service app.db app.db app.models app.audit" "billing_service app.db app.db app.models" "agent_engine_service app.db app.db app.models app.models_autonomy app.models_schedule app.agent_resources app.temporal_planner"; do set -- $l; echo "-- $1"; dc exec -T "$1" python - "${@:2}" < check_schema.py; done
echo "== status"
dc ps --format '{{.Service}}\t{{.Status}}'
