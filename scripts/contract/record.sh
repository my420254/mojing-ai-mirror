#!/bin/bash
# Records HotGo's answers for internal/contract's cases into
# internal/contract/testdata/<module>.json. See hotgo_up.sh for how HotGo is
# isolated.
#   scripts/contract/record.sh [module]
. "$(dirname "$0")/hotgo_up.sh"
go run ./scripts/contract/record -db "$db_url" -hotgo http://127.0.0.1:18000 -agent 127.0.0.1:18003 ${1:+-module "$1"}
