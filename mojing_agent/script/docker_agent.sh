#!/usr/bin/env bash
# SimpleClaw Agent — Docker 构建与生命周期管理
#
# 基于项目根目录 Dockerfile + docker-compose.yml，将服务打包为镜像并运行。
#
# 用法:
#   ./script/docker_agent.sh build              # 仅构建镜像
#   ./script/docker_agent.sh start              # 构建并启动（含 Redis）
#   ./script/docker_agent.sh stop               # 停止容器（不删）
#   ./script/docker_agent.sh restart            # 重启
#   ./script/docker_agent.sh pause              # 暂停（冻结进程）
#   ./script/docker_agent.sh unpause            # 恢复暂停
#   ./script/docker_agent.sh status             # 查看状态与健康检查
#   ./script/docker_agent.sh logs               # 跟踪日志
#   ./script/docker_agent.sh deploy             # 完整部署：备份旧容器 → 构建 → 重建
#   ./script/docker_agent.sh down               # 停止并移除 compose 栈
#
# 环境变量（可选）:
#   APP_PORT=8000       端口映射（默认 8000）
#   TAG=latest          镜像标签
#   COMPOSE_PROJECT_NAME=simpleclaw
#
# 互斥说明:
#   Docker 与宿主机 local-agent 同一时刻只能运行一个；start/restart/deploy 会自动停止 local-agent。
#   生产环境推荐: ./script/docker_agent.sh deploy
#   本地调试推荐: ./script/start_local_agent.sh（会自动停止 Docker agent）
#
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
COMPOSE_FILE="$PROJECT_ROOT/docker-compose.yml"
CONTAINER_NAME="${CONTAINER_NAME:-agent}"
IMAGE_NAME="${IMAGE_NAME:-simpleclaw-agent}"
TAG="${TAG:-latest}"
APP_PORT="${APP_PORT:-8000}"
COMPOSE_PROJECT_NAME="${COMPOSE_PROJECT_NAME:-simpleclaw}"

# shellcheck source=agent_mutex.sh
source "$SCRIPT_DIR/agent_mutex.sh"

export COMPOSE_PROJECT_NAME TAG APP_PORT

compose() {
  docker compose -f "$COMPOSE_FILE" -p "$COMPOSE_PROJECT_NAME" "$@"
}

require_docker() {
  if ! command -v docker >/dev/null 2>&1; then
    echo "[docker_agent] 未找到 docker 命令" >&2
    exit 1
  fi
}

require_env() {
  if [[ ! -f "$PROJECT_ROOT/.env" ]]; then
    echo "[docker_agent] 缺少 $PROJECT_ROOT/.env" >&2
    echo "[docker_agent] 请配置 MYSQL / VOLC / REDIS 等变量后再部署" >&2
    exit 1
  fi
}

is_legacy_container() {
  docker ps -a --format '{{.Names}}' 2>/dev/null | grep -qx "$CONTAINER_NAME" || return 1
  # compose 管理的容器带 compose 标签
  local project
  project="$(docker inspect "$CONTAINER_NAME" --format '{{ index .Config.Labels "com.docker.compose.project" }}' 2>/dev/null || true)"
  [[ -z "$project" ]]
}

backup_legacy_container() {
  if ! is_legacy_container; then
    return 0
  fi
  local backup_name image ts
  image="$(docker inspect "$CONTAINER_NAME" --format '{{.Config.Image}}' 2>/dev/null || echo unknown)"
  ts="$(date +%Y%m%d%H%M%S)"
  backup_name="${CONTAINER_NAME}-backup-${ts}"
  echo "[docker_agent] 检测到非 compose 管理的旧容器 $CONTAINER_NAME (image=$image)"
  echo "[docker_agent] 重命名为 $backup_name 以便备份..."
  docker stop "$CONTAINER_NAME" >/dev/null 2>&1 || true
  docker rename "$CONTAINER_NAME" "$backup_name"
  echo "[docker_agent] 旧容器已备份为 $backup_name"
}

cmd_build() {
  require_docker
  require_env
  echo "[docker_agent] 构建镜像 ${IMAGE_NAME}:${TAG} ..."
  cd "$PROJECT_ROOT"
  compose build --no-cache=false app
  echo "[docker_agent] 构建完成: ${IMAGE_NAME}:${TAG}"
}

cmd_start() {
  require_docker
  require_env
  cd "$PROJECT_ROOT"
  agent_mutex_prepare_docker
  echo "[docker_agent] 构建镜像..."
  compose build app
  backup_legacy_container
  echo "[docker_agent] 启动 compose 栈 (port ${APP_PORT}) ..."
  compose up -d
  wait_healthy
}

cmd_stop() {
  require_docker
  cd "$PROJECT_ROOT"
  echo "[docker_agent] 停止容器..."
  compose stop
  echo "[docker_agent] 已停止"
}

cmd_restart() {
  require_docker
  cd "$PROJECT_ROOT"
  agent_mutex_prepare_docker
  echo "[docker_agent] 重启容器..."
  compose restart
  wait_healthy
}

cmd_pause() {
  require_docker
  cd "$PROJECT_ROOT"
  compose pause
  echo "[docker_agent] 已暂停"
}

cmd_unpause() {
  require_docker
  cd "$PROJECT_ROOT"
  compose unpause
  echo "[docker_agent] 已恢复"
}

wait_healthy() {
  local url="http://127.0.0.1:${APP_PORT}/health"
  echo "[docker_agent] 等待健康检查 $url ..."
  for _ in $(seq 1 60); do
    if curl -sf "$url" >/dev/null 2>&1; then
      echo "[docker_agent] 启动成功"
      echo "[docker_agent] health:  http://127.0.0.1:${APP_PORT}/health"
      compose ps
      return 0
    fi
    sleep 2
  done
  echo "[docker_agent] 健康检查超时，请查看日志: ./script/docker_agent.sh logs" >&2
  compose ps
  return 1
}

cmd_status() {
  require_docker
  cd "$PROJECT_ROOT"
  agent_mutex_status_brief
  echo "---"
  compose ps 2>/dev/null || true
  echo "---"
  if docker ps -a --format '{{.Names}}' | grep -qx "$CONTAINER_NAME"; then
    docker inspect "$CONTAINER_NAME" --format '容器: {{.Name}}
镜像: {{.Config.Image}}
状态: {{.State.Status}}
健康: {{if .State.Health}}{{.State.Health.Status}}{{else}}n/a{{end}}' 2>/dev/null || true
  else
    echo "容器 $CONTAINER_NAME 不存在"
  fi
  echo "---"
  if curl -sf "http://127.0.0.1:${APP_PORT}/health" >/dev/null 2>&1; then
    echo "health:${APP_PORT} OK"
  else
    echo "health:${APP_PORT} FAIL"
  fi
}

cmd_logs() {
  require_docker
  cd "$PROJECT_ROOT"
  compose logs -f --tail="${TAIL:-100}" app
}

cmd_down() {
  require_docker
  cd "$PROJECT_ROOT"
  echo "[docker_agent] 停止并移除 compose 栈..."
  compose down
  echo "[docker_agent] 已移除"
}

cmd_deploy() {
  require_docker
  require_env
  cd "$PROJECT_ROOT"
  agent_mutex_prepare_docker
  echo "[docker_agent] 完整部署：先构建镜像..."
  compose build app
  echo "[docker_agent] 构建成功，切换容器..."
  backup_legacy_container
  compose up -d --force-recreate
  wait_healthy
}

usage() {
  sed -n '3,20p' "$0" | sed 's/^# \?//'
}

main() {
  local cmd="${1:-}"
  case "$cmd" in
    build)    cmd_build ;;
    start)    cmd_start ;;
    stop)     cmd_stop ;;
    restart)  cmd_restart ;;
    pause)    cmd_pause ;;
    unpause)  cmd_unpause ;;
    status)   cmd_status ;;
    logs)     cmd_logs ;;
    deploy)   cmd_deploy ;;
    down)     cmd_down ;;
    -h|--help|help|"") usage ;;
    *)
      echo "[docker_agent] 未知命令: $cmd" >&2
      usage
      exit 1
      ;;
  esac
}

main "$@"
