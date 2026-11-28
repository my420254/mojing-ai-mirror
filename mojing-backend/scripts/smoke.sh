#!/bin/bash
# Local smoke test: starts the service on 127.0.0.1:8011 with config/local.yaml,
# calls /health and /internal/agent/device-status, then stops it.
set -uo pipefail
cd "$(dirname "$0")/.."
. scripts/env.sh
export MOJING_AGENT_PROJECTION_TOKEN=local-smoke-token
export GOTOOLCHAIN=local
go build -o /tmp/mojing-server ./cmd/mojing-server || exit 1
/tmp/mojing-server >/tmp/mojing-server.log 2>&1 &
pid=$!
trap 'kill $pid 2>/dev/null; wait $pid 2>/dev/null' EXIT
for _ in $(seq 1 30); do
  curl -fsS http://127.0.0.1:8011/health >/dev/null 2>&1 && break
  sleep 0.2
done
url=http://127.0.0.1:8011/internal/agent/device-status
post() { curl -sS -w ' HTTP=%{http_code}\n' -H 'Content-Type: application/json' "$@" "$url"; }

echo "== health";        curl -sS http://127.0.0.1:8011/health; echo
echo "== no token";      post -d '{"deviceCode":"x"}'
echo "== wrong token";   post -H 'Authorization: Bearer wrong' -d '{"deviceCode":"x"}'
echo "== unknown code";  post -H "Authorization: Bearer $MOJING_AGENT_PROJECTION_TOKEN" -d '{"deviceCode":"no-such-device"}'
echo "== bad uuid";      post -H "Authorization: Bearer $MOJING_AGENT_PROJECTION_TOKEN" -d '{"deviceId":42}'

code=$(PGPASSWORD="${PGPASSWORD:-}" psql "$(go run ./scripts/dsn 2>/dev/null)" -Atc \
  "select device_code from backend.devices where deleted=false order by created_at desc limit 1" 2>/dev/null)
if [ -n "$code" ]; then
  echo "== real device (code hidden)"
  post -H "Authorization: Bearer $MOJING_AGENT_PROJECTION_TOKEN" -d "{\"deviceCode\":\"$code\"}" | sed "s/$code/<code>/g"
  echo "== single field"
  post -H "Authorization: Bearer $MOJING_AGENT_PROJECTION_TOKEN" -d "{\"deviceCode\":\"$code\",\"field\":\"battery_level\"}"
  echo "== unsupported field"
  post -H "Authorization: Bearer $MOJING_AGENT_PROJECTION_TOKEN" -d "{\"deviceCode\":\"$code\",\"field\":\"nope\"}"
else
  echo "== no device row found or psql unavailable; skipped real-device call"
fi
echo "== tasks without token (app envelope, code 61)"
curl -sS -w ' HTTP=%{http_code}\n' http://127.0.0.1:8011/api/mojing/tasks
echo "== task action validation runs before auth (code 51)"
curl -sS -w ' HTTP=%{http_code}\n' -X POST -H 'Content-Type: application/json' -d '{}' http://127.0.0.1:8011/api/mojing/tasks/x/retry
echo "== metrics (device-status series)"
curl -sS http://127.0.0.1:8011/metrics | grep -E '^(mojing_http_requests_total|mojing_app_responses_total|go_goroutines)' || echo "no series"
echo "== log tail"; tail -n 4 /tmp/mojing-server.log
