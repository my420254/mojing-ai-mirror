#!/bin/bash
# Records a running server's answers into internal/contract/testdata.
# Prefer record_self.sh: contracts follow mojing-backend (Gin + go-playground),
# not HotGo's hand-rolled quirks. This script against HotGo is only for
# comparing a module before it is migrated.
#   scripts/contract/record.sh [module]
. "$(dirname "$0")/hotgo_up.sh"
go run ./scripts/contract/record -db "$db_url" -hotgo http://127.0.0.1:18000 -agent 127.0.0.1:18003 -upstream 127.0.0.1:18004 ${1:+-module "$1"}
