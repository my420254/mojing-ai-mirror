#!/bin/bash
# Starts mojing-worker on the laptop with config/local.yaml and .env. Every
# address it talks to is on this machine.
# Do not run this while HotGo's `queue` process is up: both join the same
# *-local consumer groups.
set -euo pipefail
cd "$(dirname "$0")/.."
. scripts/env.sh
export GOTOOLCHAIN=local
if pgrep -f "hotgo.* queue" >/dev/null; then
  echo "HotGo queue is running; stop it first" >&2
  exit 1
fi
go build -o /tmp/mojing-worker ./cmd/mojing-worker
exec /tmp/mojing-worker
