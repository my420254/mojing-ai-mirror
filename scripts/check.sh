#!/bin/bash
# The pre-commit / CI gate. It never rewrites files: it fails instead.
#   scripts/check.sh          format, go.mod, vet, unit tests
#   scripts/check.sh --all    plus Postgres/Kafka integration and the HotGo contract replay
set -euo pipefail
cd "$(dirname "$0")/.."
export GOTOOLCHAIN=local GOPROXY=${GOPROXY:-https://goproxy.cn,direct}

unformatted=$(gofmt -l .)
if [ -n "$unformatted" ]; then
  echo "gofmt needed:"; echo "$unformatted"; exit 1
fi
go mod tidy -diff || { echo "go.mod/go.sum are not tidy: run go mod tidy"; exit 1; }
go vet ./...
for f in scripts/*.sh scripts/contract/*.sh; do bash -n "$f"; done
go test -count=1 ./...
if [ "${1:-}" = "--all" ]; then
  bash scripts/test_integration.sh
fi
echo "check: ok"
