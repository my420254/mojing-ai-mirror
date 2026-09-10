#!/usr/bin/env bash
# 在宿主机后台启动 SimpleClaw Agent（默认 8000）
# 与 Docker agent 互斥：启动前会自动停止 Docker 容器。
#
# 用法:
#   ./script/start_local_agent.sh              # 默认 port=8000
#   ./script/start_local_agent.sh 8003         # 指定端口
#   LOCAL_AGENT_PORT=8003 ./script/start_local_agent.sh
#
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=agent_mutex.sh
source "$SCRIPT_DIR/agent_mutex.sh"

PROJECT_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
RUN_DIR="$SCRIPT_DIR/run"
PID_FILE="$RUN_DIR/local-agent.pid"
PORT="${1:-${LOCAL_AGENT_PORT:-8000}}"

LOG_DAY="$(date +%Y-%m-%d)"
LOG_DIR="$RUN_DIR/logs/$LOG_DAY"
LOG_FILE="$LOG_DIR/local-agent.log"

mkdir -p "$RUN_DIR" "$LOG_DIR"

agent_mutex_prepare_local

if [[ -f "$PID_FILE" ]]; then
  OLD_PID="$(cat "$PID_FILE" 2>/dev/null || true)"
  if [[ -n "${OLD_PID:-}" ]] && kill -0 "$OLD_PID" 2>/dev/null; then
    OLD_PORT="$(cat "$RUN_DIR/local-agent.port" 2>/dev/null || echo '?')"
    echo "[start_local_agent] 已在运行 pid=$OLD_PID port=$OLD_PORT"
    echo "[start_local_agent] 请先执行: ./script/stop_local_agent.sh"
    exit 1
  fi
  rm -f "$PID_FILE"
fi

if (command -v lsof >/dev/null 2>&1 && lsof -nP -iTCP:"$PORT" -sTCP:LISTEN 2>/dev/null | grep -q LISTEN) || \
   (command -v ss >/dev/null 2>&1 && ss -tln 2>/dev/null | grep -q ":${PORT} "); then
  echo "[start_local_agent] 端口 ${PORT} 已被占用，请换端口或先释放" >&2
  if command -v lsof >/dev/null 2>&1; then
    lsof -nP -iTCP:"$PORT" -sTCP:LISTEN || true
  else
    ss -tln 2>/dev/null | grep ":${PORT} " || true
  fi
  exit 1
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

echo "[start_local_agent] Python: $PYTHON"
echo "[start_local_agent] 项目: $PROJECT_ROOT"
echo "[start_local_agent] 端口: $PORT"
echo "[start_local_agent] 日志: $LOG_FILE"

cd "$PROJECT_ROOT"
set -a
# shellcheck disable=SC1090
source "$ENV_FILE"
set +a

nohup "$PYTHON" -m uvicorn Mojing.api.server:app \
  --host 0.0.0.0 \
  --port "$PORT" \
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
    exit 1
  fi
  sleep 1
done

echo "[start_local_agent] 健康检查超时，进程可能仍在启动，请 tail -f $LOG_FILE" >&2
exit 0
