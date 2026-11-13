#!/bin/bash
# Sourced, not run. Starts HotGo's `http` command (no Kafka consumers) on
# 127.0.0.1:18000 against a throwaway database, with every cloud integration
# off: Agent calls go to a local stub on :18003, the external content
# services to one on :18004, Centrifugo/TOS/RTC/IoT are disabled, debug is
# off as in production. Nothing outside this machine is contacted.
#
# HotGo is built from a commit (HOTGO_REF, default HEAD) in a temporary
# worktree, so results reflect reviewed code, not whatever is uncommitted in
# the checkout.
#
# Sets: $db_url (the throwaway database), $hotgo_pid. Registers cleanup on
# EXIT; callers add their own steps with on_exit.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."
. scripts/env.sh
export GOTOOLCHAIN=local
hotgo_repo=${HOTGO_REPO:-/home/yang/HotGo}
hotgo_ref=${HOTGO_REF:-HEAD}
db=${CONTRACT_DB:-mojing_contract}
psqlc() { docker exec -i scaffold_postgres psql -v ON_ERROR_STOP=1 -q -U gczn2025 "$@"; }

exit_steps=()
on_exit() { exit_steps+=("$1"); }
run_exit_steps() {
  local i
  for ((i = ${#exit_steps[@]} - 1; i >= 0; i--)); do eval "${exit_steps[$i]}" || true; done
}
trap run_exit_steps EXIT

psqlc -d postgres -c "drop database if exists $db" -c "create database $db"
on_exit 'psqlc -d postgres -c "drop database if exists '"$db"'" >/dev/null'
psqlc -d "$db" < /home/yang/mojing/MD/mojing-agent-pg-schema-v1.sql >/dev/null
base=$(go run ./scripts/dsn)
db_url="${base%/*}/$db?${base#*\?}"
DATABASE_URL="$db_url" go run ./cmd/mojing-migrate up >/dev/null

# Gateway e2e no longer proxies to HotGo. Callers set SKIP_HOTGO=1 to keep
# only the throwaway database.
if [ "${SKIP_HOTGO:-}" = 1 ]; then
  return 0
fi
src_cfg=$hotgo_repo/server/manifest/config/config.local-http-cloud.yaml
worktree=/tmp/hotgo-contract-src
cfg_dir=$(mktemp -d /tmp/hotgo-contract-XXXX)
hotgo_log=/tmp/hotgo-contract.log
on_exit 'git -C "$hotgo_repo" worktree remove --force "$worktree" 2>/dev/null'
on_exit 'rm -rf "$cfg_dir"'

git -C "$hotgo_repo" worktree remove --force "$worktree" 2>/dev/null || rm -rf "$worktree"
git -C "$hotgo_repo" worktree add --detach "$worktree" "$hotgo_ref" >/dev/null
hotgo_dir=$worktree/server
echo "== HotGo $(git -C "$worktree" log -1 --format='%h %s')"

awk '
  /^  [a-zA-Z]+:/ { block = $1 }
  /^    enabled: true/ && (block == "centrifuge:" || block == "baiduIotOpenApi:" || block == "volcTos:" || block == "volcRtc:" || block == "deviceLicense:" || block == "deviceRegistration:") { sub(/true/, "false") }
  block == "externalServices:" && /^      baseUrl:/ { print "      baseUrl: \"http://127.0.0.1:18004\""; next }
  { print }
' "$src_cfg" | sed -E \
  -e '0,/^  debug: true/s//  debug: false/' \
  -e 's/^  address: ":8000"/  address: "127.0.0.1:18000"/' \
  -e 's/^    address: ":8099"/    address: "127.0.0.1:18099"/' \
  -e 's/127\.0\.0\.1:8099/127.0.0.1:18099/g' \
  -e 's/^      database: "Mojing"/      database: "'"$db"'"/' \
  -e 's#^    baseUrl: \*agentBaseLocal#    baseUrl: "http://127.0.0.1:18003"#' \
  > "$cfg_dir/config.yaml"
grep -q "database: \"$db\"" "$cfg_dir/config.yaml" || { echo "database override failed" >&2; exit 1; }
grep -q 'address: "127.0.0.1:18000"' "$cfg_dir/config.yaml" || { echo "port override failed" >&2; exit 1; }
[ "$(awk '/^  [a-zA-Z]+:/{b=$1} b=="externalServices:" && /baseUrl:/ && !/127\.0\.0\.1:18004/' "$cfg_dir/config.yaml")" = "" ] ||
  { echo "externalServices override failed" >&2; exit 1; }

echo "== building HotGo"
(cd "$hotgo_dir" && go build -o /tmp/hotgo-contract .)
echo "== starting HotGo on 127.0.0.1:18000"
(cd "$hotgo_dir" && AGENT_KAFKA_BOOTSTRAP_SERVERS=127.0.0.1:9092 AGENT_KAFKA_SECURITY_PROTOCOL=PLAINTEXT \
  MOJING_AGENT_PROJECTION_TOKEN=contract-agent-token \
  GF_GCFG_PATH="$cfg_dir" GF_GCFG_FILE=config.yaml exec /tmp/hotgo-contract http) > "$hotgo_log" 2>&1 &
hotgo_pid=$!
on_exit 'kill "$hotgo_pid" 2>/dev/null && wait "$hotgo_pid" 2>/dev/null'
for _ in $(seq 1 60); do
  curl -s -o /dev/null http://127.0.0.1:18000/api/mojing/tasks && break
  kill -0 "$hotgo_pid" 2>/dev/null || { echo "HotGo exited:"; tail -n 30 "$hotgo_log"; exit 1; }
  sleep 1
done
