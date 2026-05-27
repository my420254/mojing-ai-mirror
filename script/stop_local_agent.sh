#!/usr/bin/env bash
# 停止宿主机本地 SimpleClaw Agent
#
# 用法: ./script/stop_local_agent.sh
#
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
RUN_DIR="$SCRIPT_DIR/run"
PID_FILE="$RUN_DIR/local-agent.pid"

if [[ ! -f "$PID_FILE" ]]; then
  echo "[stop_local_agent] 无 PID 文件，视为未运行"
  exit 0
fi

PID="$(cat "$PID_FILE" 2>/dev/null || true)"
if [[ -z "${PID:-}" ]]; then
  rm -f "$PID_FILE" "$RUN_DIR/local-agent.port"
  echo "[stop_local_agent] PID 文件为空，已清理"
  exit 0
fi

if ! kill -0 "$PID" 2>/dev/null; then
  rm -f "$PID_FILE" "$RUN_DIR/local-agent.port"
  echo "[stop_local_agent] 进程 $PID 已不存在，已清理 PID 文件"
  exit 0
fi

echo "[stop_local_agent] 发送 SIGTERM 到 pid=$PID ..."
kill -TERM "$PID" 2>/dev/null || true

for _ in $(seq 1 30); do
  if ! kill -0 "$PID" 2>/dev/null; then
    rm -f "$PID_FILE" "$RUN_DIR/local-agent.port"
    echo "[stop_local_agent] 已停止"
    exit 0
  fi
  sleep 1
done

echo "[stop_local_agent] 超时，发送 SIGKILL ..."
kill -KILL "$PID" 2>/dev/null || true
rm -f "$PID_FILE" "$RUN_DIR/local-agent.port"
echo "[stop_local_agent] 已强制停止"
