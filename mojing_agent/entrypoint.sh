#!/bin/bash
set -euo pipefail

if [ -z "${RUNTIME_TASK_REDIS_URL:-}" ] && [ -n "${REDIS_URL:-}" ]; then
    export RUNTIME_TASK_REDIS_URL="${REDIS_URL}"
fi

exec uvicorn Mojing.api.server:app \
    --host 0.0.0.0 \
    --port 8000 \
    --workers "${UVICORN_WORKERS:-2}" \
    --timeout-graceful-shutdown "${MOJING_SHUTDOWN_DRAIN_SECONDS:-20}" \
    --log-level "${LOG_LEVEL:-info}"
