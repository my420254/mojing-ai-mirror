#!/bin/bash
# Records mojing-backend's own answers into internal/contract/testdata.
# Use this after intentional contract changes (Gin validation, auth order,
# Chinese messages). HotGo recordings are not the source of truth.
set -euo pipefail
cd "$(dirname "$0")/../.."
. scripts/env.sh
export GOTOOLCHAIN=local no_proxy="127.0.0.1,localhost${no_proxy:+,$no_proxy}" NO_PROXY="127.0.0.1,localhost${NO_PROXY:+,$NO_PROXY}"
# Fixture HMAC for POST /realtime/token. Overrides a developer .env so the
# recording does not depend on a real Centrifugo secret.
CONTRACT_REALTIME_HMAC=contract-realtime-hmac
export CONTRACT_REALTIME_HMAC

db=mojing_contract_self
psqlc() { docker exec -i scaffold_postgres psql -v ON_ERROR_STOP=1 -q -U gczn2025 "$@"; }
psqlc -d postgres -c "drop database if exists $db" -c "create database $db"
trap 'kill $(jobs -p) 2>/dev/null; wait 2>/dev/null; psqlc -d postgres -c "drop database if exists '"$db"'" >/dev/null' EXIT
psqlc -d "$db" < /home/yang/mojing/MD/mojing-agent-pg-schema-v1.sql >/dev/null
base=$(go run ./scripts/dsn)
db_url="${base%/*}/$db?${base#*\?}"
DATABASE_URL="$db_url" go run ./cmd/mojing-migrate up >/dev/null

export REDIS_DB="${MOJING_CONTRACT_REDIS_DB:-13}"
if command -v redis-cli >/dev/null 2>&1; then
  redis-cli -n "$REDIS_DB" FLUSHDB >/dev/null 2>&1 || true
fi
go build -o /tmp/mojing-server-contract ./cmd/mojing-server
DATABASE_URL="$db_url" MOJING_HTTP_ADDR=127.0.0.1:18011 REDIS_DB="$REDIS_DB" \
  MOJING_AGENT_BASE_URL=http://127.0.0.1:18003 MOJING_AGENT_PROJECTION_TOKEN=contract-agent-token \
  MOJING_SKIN_PROCESSOR_BASE_URL=http://127.0.0.1:18004 \
  MOJING_SKIN_DIARY_BASE_URL=http://127.0.0.1:18004 \
  MOJING_DEEP_RESEARCH_BASE_URL=http://127.0.0.1:18004 \
  MOJING_SKIN_VAULT_BASE_URL=http://127.0.0.1:18004 \
  MOJING_SKIN_PHOTO_PROCESSOR_BASE_URL=http://127.0.0.1:18004 \
  MOJING_VOLC_TOS_ENABLED=false \
  MOJING_CENTRIFUGE_ENABLED=false \
  MOJING_CENTRIFUGE_TOKEN_HMAC_SECRET="$CONTRACT_REALTIME_HMAC" \
  /tmp/mojing-server-contract >/tmp/mojing-server-contract.log 2>&1 &

for _ in $(seq 1 50); do
  curl -fsS http://127.0.0.1:18011/health >/dev/null 2>&1 && break
  sleep 0.1
done
curl -fsS http://127.0.0.1:18011/health >/dev/null

go run ./scripts/contract/record -db "$db_url" -hotgo http://127.0.0.1:18011 \
  -agent 127.0.0.1:18003 -upstream 127.0.0.1:18004 ${1:+-module "$1"}
