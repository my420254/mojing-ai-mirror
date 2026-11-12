#!/bin/bash
# Process-level smoke test of cmd/mojing-worker: config/local.yaml (groups
# renamed to smoke-*-local), local Kafka, a throwaway database, Centrifugo off.
# Produces one accepted and one completed event to deep_research and one
# malformed record, then checks the database, the DLQ and graceful shutdown.
set -euo pipefail
cd "$(dirname "$0")/.."
. scripts/env.sh
export GOTOOLCHAIN=local
db=mojing_worker_smoke
brokers=localhost:9092,localhost:9093,localhost:9094
psqlc() { docker exec -i scaffold_postgres psql -v ON_ERROR_STOP=1 -q -U gczn2025 "$@"; }
cfg=$(mktemp /tmp/mojing-smoke-XXXX.yaml)
log=/tmp/mojing-worker-smoke.log
cleanup() {
  [ -n "${pid:-}" ] && kill "$pid" 2>/dev/null || true
  rm -f "$cfg"
  psqlc -d postgres -c "drop database if exists $db" >/dev/null
}
trap cleanup EXIT

psqlc -d postgres -c "drop database if exists $db" -c "create database $db"
psqlc -d "$db" < /home/yang/mojing/MD/mojing-agent-pg-schema-v1.sql >/dev/null
base=$(go run ./scripts/dsn)
url="${base%/*}/$db?${base#*\?}"
DATABASE_URL="$url" go run ./cmd/mojing-migrate up >/dev/null

for t in skin_analysis skincare_cabinet deep_research skin_diary hardware_dialogue; do
  for name in "$t" "$t.dlq"; do
    docker exec kafka-1 kafka-topics --bootstrap-server localhost:9092 --create --if-not-exists \
      --topic "$name" --partitions 3 --replication-factor 3 >/dev/null 2>&1 || true
  done
done

sed -E 's/consumerGroup: "hotgo-/consumerGroup: "smoke-hotgo-/' config/local.yaml > "$cfg"

go build -o /tmp/mojing-worker ./cmd/mojing-worker
go build -o /tmp/mojing-produce ./scripts/produce
MOJING_CONFIG_FILE="$cfg" DATABASE_URL="$url" MOJING_KAFKA_BROKERS="$brokers" \
MOJING_KAFKA_SECURITY_PROTOCOL=PLAINTEXT MOJING_CENTRIFUGE_ENABLED=false \
MOJING_WORKER_ADDR=127.0.0.1:18012 /tmp/mojing-worker > "$log" 2>&1 &
pid=$!

echo "== waiting for consumer groups to join"
sleep 12
curl -fsS 127.0.0.1:18012/health >/dev/null && echo "health ok"
grep -c '"msg":"status consumer started"' "$log" | sed 's/^/status consumers started: /'
grep -c '"msg":"hardware dialogue consumer started"' "$log" | sed 's/^/dialogue consumers started: /'

task=$(/tmp/mojing-produce "$brokers")
echo "== produced task $task"
for i in $(seq 1 40); do
  status=$(psqlc -d "$db" -Atc "select status from backend.backend_tasks where task_id='$task'")
  [ "$status" = completed ] && break
  sleep 0.5
done
echo "task status: ${status:-<none>}"
echo "notifications: $(psqlc -d "$db" -Atc "select count(*) from backend.notifications where dedupe_key like 'deep_research:$task:%'")"
echo "claims: $(psqlc -d "$db" -Atc "select string_agg(status, ',' order by created_at) from backend.mq_consumed_messages where task_id='$task'")"
echo "dlq log lines: $(grep -c '"msg":"message sent to dlq"' "$log")"
curl -fsS 127.0.0.1:18012/metrics | grep -c '^go_goroutines' | sed 's/^/metrics ok: /'

kill -TERM "$pid"
for i in $(seq 1 20); do kill -0 "$pid" 2>/dev/null || break; sleep 0.5; done
if kill -0 "$pid" 2>/dev/null; then echo "shutdown: STILL RUNNING"; else echo "shutdown: clean"; fi
pid=
echo "== errors in log"
grep -E '"level":"ERROR"' "$log" | grep -v 'message sent to dlq' | cut -c1-300 || echo none
