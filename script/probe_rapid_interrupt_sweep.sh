#!/usr/bin/env bash
# 批量跑快速打断探针（800ms / 1500ms / first-event），便于对比 opener 前后行为
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
BASE_URL="${1:-http://127.0.0.1:8002}"
PYTHON="${PYTHON:-$PROJECT_ROOT/.venv/bin/python}"
if [[ ! -x "$PYTHON" ]]; then
  PYTHON="$(command -v python3)"
fi

run_case() {
  local label="$1"
  shift
  echo "========== $label =========="
  "$PYTHON" "$SCRIPT_DIR/probe_rapid_interrupt.py" --base-url "$BASE_URL" "$@"
  echo
}

stamp="$(date +%Y%m%d_%H%M%S)"
run_case "first_event (~50ms, 空 assistant chunk 后断开)" \
  --tenant-key "sweep_${stamp}_first" \
  --interrupt-on-first-event

run_case "800ms (opener 通常未完成)" \
  --tenant-key "sweep_${stamp}_800" \
  --interrupt-after-ms 800

run_case "1500ms (接近 opener 完成边界 ~2s)" \
  --tenant-key "sweep_${stamp}_1500" \
  --interrupt-after-ms 1500

echo "完成。日志: $SCRIPT_DIR/run/logs/$(date +%Y-%m-%d)/local-agent.log"
