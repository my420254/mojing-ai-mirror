#!/bin/bash
# Runs the Postgres and Kafka integration tests against a throwaway database
# on scaffold_postgres and the local three-broker Kafka. The live Mojing
# database and shared consumer groups are never touched.
set -euo pipefail
cd "$(dirname "$0")/.."
. scripts/env.sh
export GOTOOLCHAIN=local
db=mojing_worker_test
psqlc() { docker exec -i scaffold_postgres psql -v ON_ERROR_STOP=1 -q -U gczn2025 "$@"; }

psqlc -d postgres -c "drop database if exists $db" -c "create database $db"
trap 'psqlc -d postgres -c "drop database if exists '"$db"'" >/dev/null' EXIT
psqlc -d "$db" < /home/yang/mojing/MD/mojing-agent-pg-schema-v1.sql >/dev/null

base=$(go run ./scripts/dsn)
url="${base%/*}/$db?${base#*\?}"
DATABASE_URL="$url" go run ./cmd/mojing-migrate up

MOJING_TEST_DATABASE_URL="$url" \
MOJING_TEST_KAFKA_BROKERS="${MOJING_TEST_KAFKA_BROKERS:-localhost:9092,localhost:9093,localhost:9094}" \
  go test -count=1 -v -run 'Postgres|Kafka|HotGoRecording' ./internal/status/ ./internal/tasks/ "$@"
