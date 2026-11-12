#!/bin/bash
# Proves the migration history can build an empty database from scratch, is
# idempotent on a second run, and leaves the version clean. Uses a throwaway
# database on the local scaffold_postgres and drops it afterwards.
set -euo pipefail
cd "$(dirname "$0")/.."
. scripts/env.sh
export GOTOOLCHAIN=local
db=mojing_migrate_check
psqlc() { docker exec -i scaffold_postgres psql -v ON_ERROR_STOP=1 -q -U gczn2025 "$@"; }

psqlc -d postgres -c "drop database if exists $db" -c "create database $db"
trap 'psqlc -d postgres -c "drop database if exists '"$db"'" >/dev/null' EXIT

# agent.* tables belong to mojing_agent; HotGo's baseline alters them, so the
# agent schema has to exist first, exactly as in the real deployment order.
psqlc -d "$db" < /home/yang/mojing/MD/mojing-agent-pg-schema-v1.sql >/dev/null

base=$(go run ./scripts/dsn)
url="${base%/*}/$db?${base#*\?}"
go build -o /tmp/mojing-migrate ./cmd/mojing-migrate
echo "== first up";  DATABASE_URL="$url" /tmp/mojing-migrate up
echo "== second up"; DATABASE_URL="$url" /tmp/mojing-migrate up
echo "== backend tables"
psqlc -d "$db" -Atc "select count(*) from information_schema.tables where table_schema='backend'"
echo "== live db backend tables (for comparison)"
psqlc -d Mojing -Atc "select count(*) from information_schema.tables where table_schema='backend'"
