#!/usr/bin/env bash
# 在宿主机后台启动 SimpleClaw Agent（默认 8003）。
# 连接配置来自现有 .env；本机仅启动 Agent 进程。
#
# 用法:
#   ./script/start_local_agent.sh              # 默认 port=8003
#   ./script/start_local_agent.sh 8003         # 指定端口
#   LOCAL_AGENT_PORT=8003 ./script/start_local_agent.sh
#
# 默认自动建立 test PostgreSQL 的本机 kubectl 隧道。可选配置：
#   MOJING_LOCAL_KUBECONFIG=/path/to/kubeconfig.yaml
#   MOJING_LOCAL_POSTGRES_TUNNEL_PORT=5432
#   MOJING_LOCAL_POSTGRES_NAMESPACE=test
#   MOJING_LOCAL_POSTGRES_TUNNEL_DEPLOYMENT=mojing-local-pg-tunnel
#
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=agent_mutex.sh
source "$SCRIPT_DIR/agent_mutex.sh"

PROJECT_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
RUN_DIR="$SCRIPT_DIR/run"
PID_FILE="$RUN_DIR/local-agent.pid"
PORT="${1:-${LOCAL_AGENT_PORT:-8003}}"
RELOAD_FILE="$RUN_DIR/admin-reload.py"

LOG_DAY="$(date +%Y-%m-%d)"
LOG_DIR="$RUN_DIR/logs/$LOG_DAY"
LOG_FILE="$LOG_DIR/local-agent.log"
PG_TUNNEL_PID_FILE="$RUN_DIR/local-postgres-tunnel.pid"
PG_TUNNEL_LOG_FILE="$LOG_DIR/local-postgres-tunnel.log"

mkdir -p "$RUN_DIR" "$LOG_DIR"

agent_mutex_prepare_local

if [[ -f "$PID_FILE" ]]; then
  OLD_PID="$(cat "$PID_FILE" 2>/dev/null || true)"
  if [[ -n "${OLD_PID:-}" ]] && kill -0 "$OLD_PID" 2>/dev/null; then
    echo "[start_local_agent] 已在运行 pid=$OLD_PID port=$(ss -tlnp 2>/dev/null | grep -oP 'users:\(\(\"python[^)]+\).*:\K[0-9]+' || echo '?')"
    echo "[start_local_agent] 请先执行: ./script/stop_local_agent.sh"
    exit 1
  fi
  rm -f "$PID_FILE"
fi

ENV_FILE="$PROJECT_ROOT/.env"
if [[ ! -f "$ENV_FILE" ]]; then
  if docker ps --format '{{.Names}}' 2>/dev/null | grep -qx 'agent'; then
    echo "[start_local_agent] 未找到 .env，从 Docker 容器 agent 复制..."
    docker exec agent cat /app/.env > "$ENV_FILE"
    # 容器内 REDIS 可能是 redis://redis:6379，宿主机需改成本机
    if grep -q '^REDIS_URL=redis://redis:' "$ENV_FILE"; then
      sed -i 's|^REDIS_URL=redis://redis:|REDIS_URL=redis://127.0.0.1:|' "$ENV_FILE"
    fi
  else
    echo "[start_local_agent] 缺少 $ENV_FILE，且找不到 Docker 容器 agent 用于复制配置" >&2
    echo "[start_local_agent] 请复制 .env.example 为 .env 并填写 MYSQL / VOLC 等变量" >&2
    exit 1
  fi
fi

if [[ -n "${PYTHON:-}" ]]; then
  :
elif [[ -x "$PROJECT_ROOT/.venv/bin/python" ]]; then
  PYTHON="$PROJECT_ROOT/.venv/bin/python"
else
  PYTHON="$(command -v python3 || command -v python || true)"
fi
if [[ -z "$PYTHON" ]]; then
  echo "[start_local_agent] 未找到 python3" >&2
  exit 1
fi

if [[ "$PYTHON" != "$PROJECT_ROOT/.venv/bin/python" ]] && [[ ! -x "$PROJECT_ROOT/.venv/bin/python" ]]; then
  echo "[start_local_agent] 创建虚拟环境 .venv 并安装依赖..."
  "$PYTHON" -m venv "$PROJECT_ROOT/.venv"
  "$PROJECT_ROOT/.venv/bin/pip" install -r "$PROJECT_ROOT/requirements.txt" -q
  PYTHON="$PROJECT_ROOT/.venv/bin/python"
fi

is_tcp_port_open() {
  "$PYTHON" - "$1" <<'PY'
import socket
import sys

try:
    with socket.create_connection(("127.0.0.1", int(sys.argv[1])), timeout=0.3):
        pass
except OSError:
    raise SystemExit(1)
PY
}

verify_postgres_connection() {
  "$PYTHON" - <<'PY'
import asyncio
import os

import asyncpg


async def main():
    conn = await asyncio.wait_for(
        asyncpg.connect(
            os.environ["AGENT_POSTGRES_DSN"],
            server_settings={"default_transaction_read_only": "on"},
        ),
        timeout=5,
    )
    try:
        await conn.fetchval("SELECT 1")
    finally:
        await conn.close()


asyncio.run(main())
PY
}

stop_managed_postgres_tunnel() {
  [[ -f "$PG_TUNNEL_PID_FILE" ]] || return 0
  local tunnel_pid
  tunnel_pid="$(cat "$PG_TUNNEL_PID_FILE" 2>/dev/null || true)"
  if [[ -n "${tunnel_pid:-}" ]] && kill -0 "$tunnel_pid" 2>/dev/null; then
    kill -TERM "$tunnel_pid" 2>/dev/null || true
  fi
  rm -f "$PG_TUNNEL_PID_FILE"
}

start_postgres_tunnel() {
  local tunnel_port="$1"
  local namespace="${MOJING_LOCAL_POSTGRES_NAMESPACE:-test}"
  local deployment="${MOJING_LOCAL_POSTGRES_TUNNEL_DEPLOYMENT:-mojing-local-pg-tunnel}"
  local kubeconfig_file="${MOJING_LOCAL_KUBECONFIG:-}"
  local tunnel_pid
  local -a kubectl_cmd=(kubectl)

  if [[ -z "$kubeconfig_file" && -f "$PROJECT_ROOT/config/kubeconfig.yaml" ]]; then
    kubeconfig_file="$PROJECT_ROOT/config/kubeconfig.yaml"
  fi
  if [[ -n "$kubeconfig_file" ]]; then
    if [[ ! -f "$kubeconfig_file" ]]; then
      echo "[start_local_agent] 找不到 MOJING_LOCAL_KUBECONFIG: $kubeconfig_file" >&2
      return 1
    fi
    kubectl_cmd+=(--kubeconfig "$kubeconfig_file")
  elif [[ -z "${KUBECONFIG:-}" ]]; then
    echo "[start_local_agent] 缺少测试 kubeconfig；请在包内放置 config/kubeconfig.yaml，或设置 MOJING_LOCAL_KUBECONFIG" >&2
    return 1
  fi
  if ! command -v kubectl >/dev/null 2>&1; then
    echo "[start_local_agent] 未找到 kubectl，无法建立 PostgreSQL 隧道" >&2
    return 1
  fi

  if [[ -f "$PG_TUNNEL_PID_FILE" ]]; then
    tunnel_pid="$(cat "$PG_TUNNEL_PID_FILE" 2>/dev/null || true)"
    if [[ -n "${tunnel_pid:-}" ]] && kill -0 "$tunnel_pid" 2>/dev/null && is_tcp_port_open "$tunnel_port"; then
      echo "[start_local_agent] 复用 PostgreSQL 隧道 pid=$tunnel_pid port=$tunnel_port"
      return 0
    fi
    rm -f "$PG_TUNNEL_PID_FILE"
  fi

  if is_tcp_port_open "$tunnel_port"; then
    echo "[start_local_agent] 复用已有 PostgreSQL 隧道 port=$tunnel_port（非本脚本管理）"
    return 0
  fi

  echo "[start_local_agent] 建立 PostgreSQL 隧道: namespace=$namespace deployment=$deployment port=$tunnel_port"
  nohup "${kubectl_cmd[@]}" -n "$namespace" \
    port-forward "deploy/$deployment" "$tunnel_port:5432" \
    --address 127.0.0.1 \
    >> "$PG_TUNNEL_LOG_FILE" 2>&1 &
  tunnel_pid=$!
  echo "$tunnel_pid" > "$PG_TUNNEL_PID_FILE"

  for _ in $(seq 1 15); do
    if is_tcp_port_open "$tunnel_port"; then
      echo "[start_local_agent] PostgreSQL 隧道已就绪 pid=$tunnel_pid"
      return 0
    fi
    if ! kill -0 "$tunnel_pid" 2>/dev/null; then
      echo "[start_local_agent] PostgreSQL 隧道启动失败，最近日志:" >&2
      tail -30 "$PG_TUNNEL_LOG_FILE" >&2 || true
      rm -f "$PG_TUNNEL_PID_FILE"
      return 1
    fi
    sleep 1
  done

  echo "[start_local_agent] PostgreSQL 隧道未在 15 秒内就绪，最近日志:" >&2
  tail -30 "$PG_TUNNEL_LOG_FILE" >&2 || true
  stop_managed_postgres_tunnel
  return 1
}

echo "[start_local_agent] Python: $PYTHON"
echo "[start_local_agent] 项目: $PROJECT_ROOT"
echo "[start_local_agent] 端口: $PORT"
echo "[start_local_agent] 日志: $LOG_FILE"
echo "[start_local_agent] PostgreSQL 隧道日志: $PG_TUNNEL_LOG_FILE"

cd "$PROJECT_ROOT"
set -a
# shellcheck disable=SC1090
source "$ENV_FILE"
set +a

# 仅本机 Agent 端口不能被其它服务占用。PostgreSQL 隧道端口的冲突由
# start_postgres_tunnel 单独处理：已有可用隧道会被复用。
if is_tcp_port_open "$PORT"; then
  echo "[start_local_agent] 端口 ${PORT} 已被占用，请换端口或先释放" >&2
  exit 1
fi

# 优先直接连接 .env 中配置的本地 PostgreSQL（如 127.0.0.1:15432），无需启动 kubectl 隧道。
if verify_postgres_connection 2>/dev/null; then
  echo "[start_local_agent] 已直接连通本地 PostgreSQL (AGENT_POSTGRES_DSN)，跳过 kubectl 隧道"
else
  PG_TUNNEL_PORT="${MOJING_LOCAL_POSTGRES_TUNNEL_PORT:-5432}"
  export MOJING_LOCAL_POSTGRES_TUNNEL_PORT="$PG_TUNNEL_PORT"
  if ! start_postgres_tunnel "$PG_TUNNEL_PORT"; then
    exit 1
  fi

  # 将现有 DSN 的目标临时改到本机 kubectl 隧道；用户名、密码、数据库名不变。
  export AGENT_POSTGRES_DSN="$("$PYTHON" - "$PG_TUNNEL_PORT" <<'PY'
import os
import sys
from urllib.parse import urlsplit, urlunsplit

parsed = urlsplit(os.environ.get("AGENT_POSTGRES_DSN", ""))
if not parsed.scheme or not parsed.hostname:
    raise SystemExit("AGENT_POSTGRES_DSN is missing or invalid")
auth = parsed.netloc.rsplit("@", 1)[0] + "@" if "@" in parsed.netloc else ""
port = sys.argv[1]
print(urlunsplit((parsed.scheme, f"{auth}127.0.0.1:{port}", parsed.path, parsed.query, parsed.fragment)))
PY
)"

  if ! verify_postgres_connection; then
    echo "[start_local_agent] PostgreSQL 隧道已监听，但无法完成只读数据库连接；请查看 $PG_TUNNEL_LOG_FILE" >&2
    stop_managed_postgres_tunnel
    exit 1
  fi
fi

# Admin /restart 写这个 Python 文件，Uvicorn supervisor 据此替换 worker。
# 新 worker 会从磁盘重新装配所有 Prompt，旧内存缓存不会保留。
export MOJING_ADMIN_RELOAD_FILE="${MOJING_ADMIN_RELOAD_FILE:-$RELOAD_FILE}"
printf '# local reload marker\n' > "$MOJING_ADMIN_RELOAD_FILE"

nohup "$PYTHON" -m uvicorn Mojing.api.server:app \
  --host 0.0.0.0 \
  --port "$PORT" \
  --reload \
  --reload-dir "$PROJECT_ROOT" \
  --log-level info \
  >> "$LOG_FILE" 2>&1 &

NEW_PID=$!
echo "$NEW_PID" > "$PID_FILE"
echo "$PORT" > "$RUN_DIR/local-agent.port"

for _ in $(seq 1 30); do
  if curl -sf "http://127.0.0.1:${PORT}/health" >/dev/null 2>&1; then
    echo "[start_local_agent] 启动成功 pid=$NEW_PID"
    echo "[start_local_agent] health: http://127.0.0.1:${PORT}/health"
    echo "[start_local_agent] 探针示例:"
    echo "  python3 script/probe_rapid_interrupt.py --base-url http://127.0.0.1:${PORT} --interrupt-after-ms 1500"
    exit 0
  fi
  if ! kill -0 "$NEW_PID" 2>/dev/null; then
    echo "[start_local_agent] 进程已退出，最近日志:" >&2
    tail -30 "$LOG_FILE" >&2 || true
    rm -f "$PID_FILE"
    stop_managed_postgres_tunnel
    exit 1
  fi
  sleep 1
done

echo "[start_local_agent] 健康检查超时，停止本次启动的 Agent 与 PostgreSQL 隧道；最近日志:" >&2
tail -30 "$LOG_FILE" >&2 || true
kill -TERM "$NEW_PID" 2>/dev/null || true
rm -f "$PID_FILE" "$RUN_DIR/local-agent.port"
stop_managed_postgres_tunnel
exit 1
