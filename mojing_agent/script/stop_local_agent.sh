#!/usr/bin/env bash
# 停止宿主机本地 SimpleClaw Agent
#
# 用法: ./script/stop_local_agent.sh
#
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
RUN_DIR="$SCRIPT_DIR/run"
PID_FILE="$RUN_DIR/local-agent.pid"
PG_TUNNEL_PID_FILE="$RUN_DIR/local-postgres-tunnel.pid"

stop_postgres_tunnel() {
  [[ -f "$PG_TUNNEL_PID_FILE" ]] || return 0
  local tunnel_pid
  tunnel_pid="$(cat "$PG_TUNNEL_PID_FILE" 2>/dev/null || true)"
  if [[ -n "${tunnel_pid:-}" ]] && kill -0 "$tunnel_pid" 2>/dev/null; then
    echo "[stop_local_agent] 停止 PostgreSQL 隧道 pid=$tunnel_pid ..."
    kill -TERM "$tunnel_pid" 2>/dev/null || true
  fi
  rm -f "$PG_TUNNEL_PID_FILE"
}

if [[ ! -f "$PID_FILE" ]]; then
  rm -f "$RUN_DIR/local-agent.port"
  echo "[stop_local_agent] 无本地 Agent PID 文件，跳过 Agent 停止"
else
  PID="$(cat "$PID_FILE" 2>/dev/null || true)"
  if [[ -z "${PID:-}" ]]; then
    rm -f "$PID_FILE" "$RUN_DIR/local-agent.port"
    echo "[stop_local_agent] Agent PID 文件为空，已清理"
  elif ! kill -0 "$PID" 2>/dev/null; then
    rm -f "$PID_FILE" "$RUN_DIR/local-agent.port"
    echo "[stop_local_agent] Agent 进程 $PID 已不存在，已清理 PID 文件"
  else
    echo "[stop_local_agent] 发送 SIGTERM 到 Agent pid=$PID ..."
    kill -TERM "$PID" 2>/dev/null || true

    for _ in $(seq 1 30); do
      if ! kill -0 "$PID" 2>/dev/null; then
        rm -f "$PID_FILE" "$RUN_DIR/local-agent.port"
        echo "[stop_local_agent] Agent 已停止"
        break
      fi
      sleep 1
    done

    if kill -0 "$PID" 2>/dev/null; then
      echo "[stop_local_agent] Agent 停止超时，发送 SIGKILL ..."
      kill -KILL "$PID" 2>/dev/null || true
      rm -f "$PID_FILE" "$RUN_DIR/local-agent.port"
      echo "[stop_local_agent] Agent 已强制停止"
    fi
  fi
fi

# 只停止由 start_local_agent.sh 记录的隧道；手动建立的 port-forward 不会受影响。
stop_postgres_tunnel
