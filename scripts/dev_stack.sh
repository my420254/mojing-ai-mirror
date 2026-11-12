#!/bin/bash
# Local development stack, in the same shape as production:
#
#   :8000  gateway (nginx, deploy/gateway)   <- mini program and mojing_agent
#            migrated routes -> mojing-server 127.0.0.1:8011
#            everything else -> HotGo http    127.0.0.1:8001
#   :8012  mojing-worker   owns the local Kafka consumer groups
#   :8003  mojing_agent    started with its own script when not running
#
# HotGo runs only its `http` command: its `queue` consumers would share the
# consumer groups with mojing-worker and split the partitions.
# Realtime push uses the Centrifugo settings of HotGo's config.yaml, so the
# mini program gets the same events whichever process sends them.
#
#   scripts/dev_stack.sh up | down | status | logs <hotgo|server|worker|gateway>
#   scripts/dev_stack.sh reload   rebuild and restart mojing-server and mojing-worker
set -euo pipefail
cd "$(dirname "$0")/.."
root=$PWD
. scripts/env.sh
export GOTOOLCHAIN=local

hotgo_src=${HOTGO_SRC:-/home/yang/HotGo/server}
hotgo_cfg=$hotgo_src/manifest/config/config.yaml
agent_dir=${AGENT_DIR:-/home/yang/mojing/mojing_agent}
state=${XDG_STATE_HOME:-$HOME/.local/state}/mojing-dev
gateway=mojing-gateway
mkdir -p "$state/bin" "$state/log" "$state/run"
chmod 700 "$state"

listening() { ss -ltn 2>/dev/null | awk '{print $4}' | grep -qE "(^|:)$1\$"; }
alive() { [ -f "$state/run/$1.pid" ] && kill -0 "$(cat "$state/run/$1.pid")" 2>/dev/null; }
wait_http() { # url, seconds
  for _ in $(seq 1 $(($2 * 5))); do curl -s -o /dev/null --noproxy '*' "$1" && return 0; sleep 0.2; done
  return 1
}
# start <name> <workdir> <command...>: the subshell execs the service, so $!
# is the service itself, leader of its own session (stop kills the group),
# and nothing keeps this script's stdout open.
start() {
  local name=$1 dir=$2; shift 2
  (cd "$dir" || exit 1; exec setsid "$@" >> "$state/log/$name.log" 2>&1 < /dev/null) &
  echo $! > "$state/run/$name.pid"
}
stop() {
  alive "$1" || { rm -f "$state/run/$1.pid"; return 0; }
  local pid; pid=$(cat "$state/run/$1.pid")
  kill -TERM -- "-$pid" 2>/dev/null || kill -TERM "$pid" 2>/dev/null || true
  for _ in $(seq 1 50); do kill -0 "$pid" 2>/dev/null || break; sleep 0.2; done
  kill -KILL -- "-$pid" 2>/dev/null || true
  rm -f "$state/run/$1.pid"
}

# yaml_block_value <block> <key>: a scalar under mojing.<block> in HotGo's config.
yaml_block_value() {
  awk -v blk="  $1:" -v key="$2" '
    $0 == blk { inblk = 1; next }
    inblk && /^  [a-zA-Z]/ { inblk = 0 }
    inblk && $1 == key":" { v = $2; gsub(/"/, "", v); print v; exit }
  ' "$hotgo_cfg"
}

centrifuge_env() {
  local enabled url key
  enabled=$(yaml_block_value centrifuge enabled)
  url=$(yaml_block_value centrifuge apiUrl)
  key=$(yaml_block_value centrifuge apiKey)
  if [ "$enabled" = true ] && [ -n "$url" ] && [ -n "$key" ]; then
    export MOJING_CENTRIFUGE_ENABLED=true MOJING_CENTRIFUGE_API_URL="$url" MOJING_CENTRIFUGE_API_KEY="$key"
  else
    export MOJING_CENTRIFUGE_ENABLED=false
  fi
}

# external_env: mojing.externalServices.<service>.baseUrl from HotGo's config,
# so both servers read the same content services.
external_env() {
  local svc var url
  for pair in skinProcessor:MOJING_SKIN_PROCESSOR_BASE_URL skinDiary:MOJING_SKIN_DIARY_BASE_URL \
      deepResearch:MOJING_DEEP_RESEARCH_BASE_URL skinVault:MOJING_SKIN_VAULT_BASE_URL \
      skinPhotoProcessor:MOJING_SKIN_PHOTO_PROCESSOR_BASE_URL; do
    svc=${pair%%:*} var=${pair#*:}
    url=$(awk -v svc="    $svc:" '
      /^  [a-zA-Z]/ { ext = ($1 == "externalServices:"); next }
      ext && /^    [a-zA-Z]/ { cur = ($0 == svc); next }
      ext && cur && $1 == "baseUrl:" { v = $2; gsub(/"/, "", v); print v; exit }
    ' "$hotgo_cfg")
    [ -n "$url" ] && export "$var=$url"
  done
  return 0
}

up_hotgo() {
  alive hotgo && return 0
  if pgrep -f 'hotgo.* queue' >/dev/null; then
    echo "a HotGo queue process is running; stop it first (it shares consumer groups with mojing-worker)" >&2; exit 1
  fi
  listening 8001 && { echo "port 8001 is taken" >&2; exit 1; }
  echo "== build HotGo (working tree)"
  (cd "$hotgo_src" && go build -o "$state/bin/hotgo" .)
  # Same file, only the listen address moves behind the gateway. It holds
  # secrets, so it lives in the private state directory.
  mkdir -p "$state/hotgo"
  sed -E 's/^  address: ":8000"/  address: "127.0.0.1:8001"/' "$hotgo_cfg" > "$state/hotgo/config.yaml"
  chmod 600 "$state/hotgo/config.yaml"
  grep -q 'address: "127.0.0.1:8001"' "$state/hotgo/config.yaml" || { echo "HotGo address override failed" >&2; exit 1; }
  AGENT_KAFKA_BOOTSTRAP_SERVERS=127.0.0.1:9092,127.0.0.1:9093,127.0.0.1:9094 AGENT_KAFKA_SECURITY_PROTOCOL=PLAINTEXT \
  AGENT_KAFKA_USERNAME= AGENT_KAFKA_PASSWORD= AGENT_KAFKA_SASL_MECHANISM= \
  GF_GCFG_PATH="$state/hotgo" GF_GCFG_FILE=config.yaml \
    start hotgo "$hotgo_src" "$state/bin/hotgo" http
  wait_http http://127.0.0.1:8001/api/mojing/tasks 60 || { tail -20 "$state/log/hotgo.log"; exit 1; }
  echo "ok   HotGo http on 127.0.0.1:8001"
}

up_backend() {
  centrifuge_env
  external_env
  echo "== build mojing-backend"
  go build -o "$state/bin/mojing-server" ./cmd/mojing-server
  go build -o "$state/bin/mojing-worker" ./cmd/mojing-worker
  if ! alive server; then
    MOJING_HTTP_ADDR=127.0.0.1:8011 start server "$root" "$state/bin/mojing-server"
    wait_http http://127.0.0.1:8011/health 20 || { tail -20 "$state/log/server.log"; exit 1; }
  fi
  echo "ok   mojing-server on 127.0.0.1:8011 (push: $MOJING_CENTRIFUGE_ENABLED)"
  # A worker started by run_worker_local.sh holds the same groups.
  pkill -f '^/tmp/mojing-worker$' 2>/dev/null && sleep 2 || true
  if ! alive worker; then
    MOJING_WORKER_ADDR=127.0.0.1:8012 start worker "$root" "$state/bin/mojing-worker"
    wait_http http://127.0.0.1:8012/health 20 || { tail -20 "$state/log/worker.log"; exit 1; }
  fi
  echo "ok   mojing-worker on 127.0.0.1:8012 (push: $MOJING_CENTRIFUGE_ENABLED)"
}

up_gateway() {
  if docker ps --format '{{.Names}}' | grep -qx "$gateway"; then
    docker restart "$gateway" >/dev/null   # reloads the template
  else
    listening 8000 && { echo "port 8000 is taken by something else" >&2; exit 1; }
    # Docker Desktop: reach WSL through the host gateway, by IPv4 literal
    # (host.docker.internal also resolves to an unreachable IPv6 address).
    local host_ip
    host_ip=$(docker run --rm nginx:1.27-alpine getent ahostsv4 host.docker.internal | awk 'NR==1{print $1}')
    [ -n "$host_ip" ] || { echo "cannot resolve host.docker.internal" >&2; exit 1; }
    docker rm -f "$gateway" >/dev/null 2>&1 || true
    docker run -d --name "$gateway" --restart unless-stopped -p 127.0.0.1:8000:8000 \
      -v "$root/deploy/gateway/default.conf.template:/etc/nginx/templates/default.conf.template:ro" \
      -e HOTGO_UPSTREAM="$host_ip:8001" -e MOJING_BACKEND_UPSTREAM="$host_ip:8011" -e GATEWAY_LISTEN=8000 \
      nginx:1.27-alpine >/dev/null
  fi
  wait_http http://127.0.0.1:8000/gateway/health 20 || { docker logs "$gateway" 2>&1 | tail -20; exit 1; }
  echo "ok   gateway on 127.0.0.1:8000"
}

# agent_worktree: a detached checkout of mojing_agent's HEAD that shares the
# working tree's .env and .venv, for when uncommitted work there does not start.
agent_worktree() {
  local wt=$state/agent-src head
  head=$(git -C "$agent_dir" rev-parse HEAD)
  if [ -d "$wt/.git" ] || [ -f "$wt/.git" ]; then
    git -C "$wt" checkout -q --detach "$head"
  else
    git -C "$agent_dir" worktree add -q --detach "$wt" "$head"
  fi
  ln -sfn "$agent_dir/.env" "$wt/.env"
  ln -sfn "$agent_dir/.venv" "$wt/.venv"
  echo "$wt"
}

up_agent() {
  if listening 8003; then echo "ok   mojing_agent already on :8003"; return 0; fi
  echo "== start mojing_agent (working tree, its own script)"
  if bash "$agent_dir/script/start_local_agent.sh" 8003 > "$state/log/agent-start.log" 2>&1 && listening 8003; then
    echo "ok   mojing_agent on :8003 (working tree)"; return 0
  fi
  grep -E 'Error|error:' "$state/log/agent-start.log" | tail -2 || true
  local wt; wt=$(agent_worktree)
  echo "warn the working tree does not start; using HEAD $(git -C "$wt" rev-parse --short HEAD) in $wt"
  if bash "$wt/script/start_local_agent.sh" 8003 > "$state/log/agent-start.log" 2>&1 && listening 8003; then
    echo "ok   mojing_agent on :8003 (HEAD)"; return 0
  fi
  tail -20 "$state/log/agent-start.log"; return 1
}

status() {
  printf '%-14s %-22s %s\n' component address health
  row() { printf '%-14s %-22s %s\n' "$1" "$2" "$(curl -s -o /dev/null -w '%{http_code}' --noproxy '*' -m 3 "$3" || true)"; }
  row gateway  127.0.0.1:8000 http://127.0.0.1:8000/gateway/health
  row hotgo    127.0.0.1:8001 http://127.0.0.1:8001/api/mojing/tasks
  row server   127.0.0.1:8011 http://127.0.0.1:8011/health
  row worker   127.0.0.1:8012 http://127.0.0.1:8012/health
  row agent    127.0.0.1:8003 http://127.0.0.1:8003/health
}

case "${1:-status}" in
  up)     up_hotgo; up_backend; up_gateway; up_agent; status ;;
  reload) stop worker; stop server; up_backend; up_gateway; status ;;
  down)   docker rm -f "$gateway" >/dev/null 2>&1 || true; stop worker; stop server; stop hotgo; echo "stopped (mojing_agent left running)";;
  status) status ;;
  logs)   if [ "${2:-}" = gateway ]; then docker logs --tail 50 "$gateway"; else tail -n 50 "$state/log/${2:?component}.log"; fi ;;
  *)      echo "usage: $0 up|down|reload|status|logs <component>" >&2; exit 2 ;;
esac
