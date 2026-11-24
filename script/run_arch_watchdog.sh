#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
AGENT_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

if [[ -x "${AGENT_ROOT}/.venv/bin/python" ]]; then
  PYTHON_BIN="${AGENT_ROOT}/.venv/bin/python"
else
  PYTHON_BIN="$(command -v python3)"
fi

exec "${PYTHON_BIN}" "${SCRIPT_DIR}/arch_watchdog.py" "$@"
