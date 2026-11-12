#!/bin/bash
# Shadow run against the cloud test Kafka (config/cloud-shadow.yaml).
# Read-only towards the cloud; writes only the local mojing_shadow database.
#   MOJING_KAFKA_START=earliest   replay the retained log into a fresh group
#   SHADOW_RESET=1                drop and rebuild mojing_shadow first
set -euo pipefail
cd "$(dirname "$0")/.."
. scripts/env.sh
export GOTOOLCHAIN=local
for name in MOJING_CLOUD_KAFKA_BROKERS MOJING_CLOUD_KAFKA_USERNAME MOJING_CLOUD_KAFKA_PASSWORD MOJING_PG_PASSWORD; do
  if [ -z "${!name:-}" ]; then
    echo "$name is empty in .env" >&2
    exit 1
  fi
done

db=mojing_shadow
psqlc() { docker exec -i scaffold_postgres psql -v ON_ERROR_STOP=1 -q -U gczn2025 "$@"; }
if [ "${SHADOW_RESET:-0}" = 1 ]; then
  psqlc -d postgres -c "drop database if exists $db"
fi
if ! psqlc -d postgres -Atc "select 1 from pg_database where datname='$db'" | grep -q 1; then
  psqlc -d postgres -c "create database $db"
  psqlc -d "$db" < /home/yang/mojing/MD/mojing-agent-pg-schema-v1.sql >/dev/null
fi
export MOJING_CONFIG_FILE=config/cloud-shadow.yaml
DATABASE_URL="$(go run ./scripts/dsn)" go run ./cmd/mojing-migrate up >/dev/null

go build -o /tmp/mojing-worker-shadow ./cmd/mojing-worker
MOJING_WORKER_MODE=shadow MOJING_WORKER_ADDR="${MOJING_WORKER_ADDR:-127.0.0.1:18013}" \
  exec /tmp/mojing-worker-shadow
