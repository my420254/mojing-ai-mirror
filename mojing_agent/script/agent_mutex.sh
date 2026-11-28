#!/usr/bin/env bash
# SimpleClaw 单实例互斥：Docker agent 与宿主机 local-agent 同一时刻只能运行一个
#
# 被 start_local_agent.sh / docker_agent.sh source 使用，勿直接执行。
#
set -euo pipefail

_AGENT_MUTEX_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
_AGENT_MUTEX_CONTAINER="${CONTAINER_NAME:-agent}"
_AGENT_MUTEX_COMPOSE_PROJECT="${COMPOSE_PROJECT_NAME:-simpleclaw}"
_AGENT_MUTEX_COMPOSE_FILE="${COMPOSE_FILE:-$(cd "$_AGENT_MUTEX_DIR/.." && pwd)/docker-compose.yml}"

agent_mutex_compose() {
  docker compose -f "$_AGENT_MUTEX_COMPOSE_FILE" -p "$_AGENT_MUTEX_COMPOSE_PROJECT" "$@" 2>/dev/null || true
}

agent_mutex_is_docker_running() {
  docker ps --format '{{.Names}}' 2>/dev/null | grep -qx "$_AGENT_MUTEX_CONTAINER"
}

agent_mutex_is_local_running() {
  local pid_file="$_AGENT_MUTEX_DIR/run/local-agent.pid"
  local pid
  [[ -f "$pid_file" ]] || return 1
  pid="$(cat "$pid_file" 2>/dev/null || true)"
  [[ -n "${pid:-}" ]] && kill -0 "$pid" 2>/dev/null
}

agent_mutex_stop_local() {
  if agent_mutex_is_local_running; then
    echo "[agent_mutex] 停止宿主机 local-agent ..."
    "$_AGENT_MUTEX_DIR/stop_local_agent.sh"
    return 0
  fi
  # 清理陈旧 PID
  if [[ -f "$_AGENT_MUTEX_DIR/run/local-agent.pid" ]]; then
    rm -f "$_AGENT_MUTEX_DIR/run/local-agent.pid" "$_AGENT_MUTEX_DIR/run/local-agent.port"
  fi
  return 0
}

agent_mutex_stop_docker() {
  if agent_mutex_is_docker_running; then
    echo "[agent_mutex] 停止 Docker agent 容器 ..."
    if agent_mutex_compose ps --status running -q app 2>/dev/null | grep -q .; then
      agent_mutex_compose stop
    else
      docker stop "$_AGENT_MUTEX_CONTAINER" >/dev/null 2>&1 || true
    fi
    echo "[agent_mutex] Docker agent 已停止"
  fi
}

# 启动 Docker 前：关掉宿主机实例
agent_mutex_prepare_docker() {
  agent_mutex_stop_local
}

# 启动宿主机实例前：关掉 Docker
agent_mutex_prepare_local() {
  agent_mutex_stop_docker
}

agent_mutex_status_brief() {
  echo "[agent_mutex] Docker agent: $(agent_mutex_is_docker_running && echo running || echo stopped)"
  echo "[agent_mutex] Local agent:  $(agent_mutex_is_local_running && echo running || echo stopped)"
}
