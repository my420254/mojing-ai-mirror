#!/bin/bash
# End-to-end check of the strangler gateway on one throwaway database:
#   nginx (deploy/gateway) on 127.0.0.1:18080
#     migrated modules    -> mojing-backend 127.0.0.1:18011
#     unmatched paths     -> gateway 404
# Replays every recorded module through the gateway, then checks that a
# HotGo route works with the same token, and that trace ids and the upstream
# header are right. Both servers use the record tool's stubs for the Agent
# (:18003) and the external services (:18004). Nothing outside this machine
# is contacted.
hotgo_up="$(dirname "$0")/contract/hotgo_up.sh"
if [ ! -f "$hotgo_up" ]; then
  echo "gateway_e2e.sh requires retired scripts/contract harness; run 'bash scripts/check.sh --all' instead." >&2
  exit 2
fi
SKIP_HOTGO=1 CONTRACT_DB=mojing_gateway . "$hotgo_up"

gw=http://127.0.0.1:18080
api_log=/tmp/mojing-server-gateway.log
container=mojing-gateway-e2e
token=contract-token-user-a

export REDIS_DB="${MOJING_CONTRACT_REDIS_DB:-13}"
if command -v redis-cli >/dev/null 2>&1; then
  redis-cli -n "$REDIS_DB" FLUSHDB >/dev/null 2>&1 || true
fi
go build -o /tmp/mojing-server-gateway ./cmd/mojing-server
DATABASE_URL="$db_url" MOJING_HTTP_ADDR=127.0.0.1:18011 REDIS_DB="$REDIS_DB" \
  MOJING_AGENT_BASE_URL=http://127.0.0.1:18003 MOJING_AGENT_PROJECTION_TOKEN=contract-agent-token \
  MOJING_SKIN_PROCESSOR_BASE_URL=http://127.0.0.1:18004 MOJING_SKIN_DIARY_BASE_URL=http://127.0.0.1:18004 \
  MOJING_DEEP_RESEARCH_BASE_URL=http://127.0.0.1:18004 MOJING_SKIN_VAULT_BASE_URL=http://127.0.0.1:18004 \
  MOJING_SKIN_PHOTO_PROCESSOR_BASE_URL=http://127.0.0.1:18004 \
  MOJING_CENTRIFUGE_ENABLED=false \
  MOJING_CENTRIFUGE_TOKEN_HMAC_SECRET="${CONTRACT_REALTIME_HMAC:-contract-realtime-hmac}" \
  /tmp/mojing-server-gateway > "$api_log" 2>&1 &
api_pid=$!
on_exit 'kill "$api_pid" 2>/dev/null && wait "$api_pid" 2>/dev/null; command -v redis-cli >/dev/null 2>&1 && redis-cli -n "$REDIS_DB" FLUSHDB >/dev/null 2>&1 || true'

# Docker Desktop: --network host is the VM's network, not WSL's, so the port
# is published and the upstreams are reached through the host gateway.
# host.docker.internal (and host-gateway) also resolve to an unreachable IPv6
# address; nginx adds every address of an upstream name and, with retries
# off, a request sent there fails with 502. So the IPv4 address is resolved
# once and passed as a literal.
export no_proxy="127.0.0.1,localhost${no_proxy:+,$no_proxy}" NO_PROXY="127.0.0.1,localhost${NO_PROXY:+,$NO_PROXY}"
host_ip=$(docker run --rm nginx:1.27-alpine getent ahostsv4 host.docker.internal | awk 'NR==1{print $1}')
[ -n "$host_ip" ] || { echo "cannot resolve host.docker.internal to IPv4" >&2; exit 1; }
docker rm -f "$container" >/dev/null 2>&1 || true
docker run -d --name "$container" -p 127.0.0.1:18080:18080 \
  -v "$PWD/deploy/gateway/default.conf.template:/etc/nginx/templates/default.conf.template:ro" \
  -e MOJING_BACKEND_UPSTREAM="$host_ip:18011" -e GATEWAY_LISTEN=18080 \
  nginx:1.27-alpine >/dev/null
on_exit 'docker rm -f "$container" >/dev/null 2>&1'

for _ in $(seq 1 50); do
  curl -fsS "$gw/gateway/health" >/dev/null 2>&1 && curl -fsS http://127.0.0.1:18011/health >/dev/null 2>&1 && break
  sleep 0.2
done
curl -fsS "$gw/gateway/health" >/dev/null || { docker logs "$container" | tail -20; exit 1; }

fail=0
check() { # name, expected, actual
  if [ "$2" = "$3" ]; then echo "ok   $1"; else echo "FAIL $1: want [$2] got [$3]"; fail=1; fi
}
upstream_of() { curl -sS -o /dev/null -D - -H "Authorization: Bearer $token" "$@" | tr -d '\r' | awk -F': ' 'tolower($1)=="x-mojing-upstream"{print $2}'; }
code_of() { curl -sS -H "Authorization: Bearer $token" "$@" | python3 -c 'import json,sys; print(json.load(sys.stdin)["code"])'; }

echo "== contract replay through the gateway"
go run ./scripts/contract/record -check -db "$db_url" -hotgo "$gw" -agent 127.0.0.1:18003 -upstream 127.0.0.1:18004 || fail=1

echo "== routing"
check "tasks list -> mojing-backend"   mojing-backend "$(upstream_of "$gw/api/mojing/tasks")"
check "task detail -> mojing-backend"  mojing-backend "$(upstream_of "$gw/api/mojing/tasks/ct-requested")"
check "tasksX unrouted"            404        "$(curl -s -o /dev/null -w '%{http_code}' -H "Authorization: Bearer $token" "$gw/api/mojing/tasksX")"
check "skin analysis -> mojing-backend" mojing-backend "$(upstream_of "$gw/api/mojing/skin-analyses/sa-1")"
check "skin diary -> mojing-backend" mojing-backend "$(upstream_of "$gw/api/mojing/skin-diaries/latest")"
check "deep reports -> mojing-backend" mojing-backend "$(upstream_of "$gw/api/mojing/deep-reports")"
check "skincare cabinet -> mojing-backend" mojing-backend "$(upstream_of "$gw/api/mojing/skincare-cabinet/products")"
check "media assets -> mojing-backend" mojing-backend "$(upstream_of "$gw/api/mojing/media/assets/00000000-0000-0000-0000-000000000001")"
check "realtime token -> mojing-backend" mojing-backend "$(upstream_of -X POST -H 'Content-Type: application/json' -d '{}' "$gw/api/mojing/realtime/token")"
check "skin photos -> mojing-backend" mojing-backend "$(upstream_of -X POST -H 'Content-Type: application/json' -d '{}' "$gw/api/mojing/skin-photos/process")"
check "auth me -> mojing-backend" mojing-backend "$(upstream_of "$gw/api/mojing/auth/me")"
check "devices my -> mojing-backend" mojing-backend "$(upstream_of "$gw/api/mojing/devices/my")"
check "device bind -> mojing-backend" mojing-backend "$(upstream_of -X POST "$gw/api/mojing/devices/00000000-0000-0000-0000-000000000001/bind")"
check "device commands -> mojing-backend" mojing-backend "$(upstream_of -X POST "$gw/api/mojing/devices/00000000-0000-0000-0000-000000000001/commands")"
check "device pairing -> mojing-backend" mojing-backend "$(upstream_of -X POST "$gw/api/mojing/device-pairing/sessions")"
check "device license -> mojing-backend" mojing-backend "$(upstream_of "$gw/api/mojing/devices/00000000-0000-0000-0000-000000000001/license")"
check "device firmware -> mojing-backend" mojing-backend "$(upstream_of "$gw/api/mojing/devices/00000000-0000-0000-0000-000000000001/firmware/latest")"
check "app events batch -> mojing-backend" mojing-backend "$(upstream_of -X POST -H 'Content-Type: application/json' -d '{"events":[]}' "$gw/api/v1/app-events/batch")"
check "chat sessions -> mojing-backend" mojing-backend "$(upstream_of "$gw/api/mojing/chat/sessions")"
check "messages sync -> mojing-backend" mojing-backend "$(upstream_of -X POST -H 'Content-Type: application/json' -d '{}' "$gw/api/mojing/messages/sync")"
check "chat sessions auth"         0          "$(code_of "$gw/api/mojing/chat/sessions")"
check "internal agent -> mojing-backend" mojing-backend "$(upstream_of -X POST -H 'Content-Type: application/json' -d '{}' "$gw/internal/agent/device-status")"
check "metrics not exposed"        404        "$(curl -s -o /dev/null -w '%{http_code}' "$gw/metrics")"

echo "== trace id"
got=$(curl -sS -o /dev/null -D - -H 'X-Trace-Id: gw-e2e-trace-1' "$gw/api/mojing/tasks" | tr -d '\r' | awk -F': ' 'tolower($1)=="x-trace-id"{print $2; exit}')
check "caller trace kept"          gw-e2e-trace-1 "$got"
sleep 0.3
check "trace reaches mojing-backend log" 1 "$(grep -c '"trace_id":"gw-e2e-trace-1"' "$api_log" | head -1 | awk '{print ($1>0)?1:0}')"
got=$(curl -sS -o /dev/null -D - -H 'X-Trace-Id: bad trace' "$gw/api/mojing/tasks" | tr -d '\r' | awk -F': ' 'tolower($1)=="x-trace-id"{print $2; exit}')
check "hostile trace replaced"     1 "$([ -n "$got" ] && [ "$got" != "bad trace" ] && echo 1 || echo 0)"

echo "== gateway access log (last 3)"
docker logs "$container" 2>/dev/null | grep '^{' | tail -3
echo "== gateway errors"
docker logs "$container" 2>&1 | grep -E '\[(error|crit|alert|emerg)\]' | tail -10 || echo "none"
exit $fail
