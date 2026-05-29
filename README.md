# SimpleClaw

SimpleClaw 是魔镜 Agent 服务（FastAPI + Uvicorn），提供 `/v1/chat/completions`、会话管理、工具调用等能力。

## Docker 部署（推荐）

生产环境建议使用 Docker 运行，包含 **Agent 应用** 与 **Redis** 两个容器。

### 前置条件

1. 已安装 Docker 与 Docker Compose v2
2. 项目根目录存在 `.env`（可参考 `.env.example`，需配置 MySQL、火山引擎等变量）
3. 宿主机 **8000** 端口未被占用

### 快速启动

```bash
cd /root/zyj/SimpleClaw

# 首次部署或代码更新后（构建镜像 → 启动容器）
./script/docker_agent.sh deploy
```

部署成功后访问：

- 健康检查：<http://127.0.0.1:8000/health>
- Chat Completions：`POST http://127.0.0.1:8000/v1/chat/completions`

### 常用命令

```bash
./script/docker_agent.sh status    # 查看容器状态与健康检查
./script/docker_agent.sh logs      # 跟踪 Agent 日志
./script/docker_agent.sh restart   # 重启（不重新构建）
./script/docker_agent.sh stop      # 停止容器
./script/docker_agent.sh pause     # 暂停（冻结进程）
./script/docker_agent.sh unpause   # 恢复暂停
./script/docker_agent.sh build     # 仅构建镜像
./script/docker_agent.sh down      # 停止并移除 compose 栈
```

### 架构说明

| 组件 | 容器名 | 说明 |
|------|--------|------|
| Agent | `agent` | 镜像 `simpleclaw-agent:latest`，对外暴露 **8000** |
| Redis | `simpleclaw-redis-1` | 供 Agent 使用，地址 `redis://redis:6379/0` |

配置文件：

- `Dockerfile` — 构建镜像
- `docker-compose.yml` — 编排 app + redis
- `entrypoint.sh` — 容器内启动 Uvicorn

可选环境变量（启动前 export）：

| 变量 | 默认值 | 说明 |
|------|--------|------|
| `APP_PORT` | `8000` | 宿主机映射端口 |
| `TAG` | `latest` | 镜像标签 |
| `COMPOSE_PROJECT_NAME` | `simpleclaw` | Compose 项目名 |

### 与宿主机本地启动互斥

Docker Agent 与宿主机 `start_local_agent.sh` **同一时刻只能运行一个**。

- 执行 `docker_agent.sh start/deploy/restart` 时，会自动停止宿主机 local-agent
- 执行 `start_local_agent.sh` 时，会自动停止 Docker `agent` 容器

| 场景 | 命令 | 端口 |
|------|------|------|
| 生产 / 正式环境 | `./script/docker_agent.sh deploy` | 8000 |
| 本地调试（热重载等） | `./script/start_local_agent.sh` | 8000 |

### 魔镜后端对接

魔镜 Java 后端（`ruoyi-vue-pro`，dev profile）通过环境变量指向 Agent：

```bash
MOJING_AGENT_BACKEND_URL=http://127.0.0.1:8000
```

后端会将请求转发到 `{agent-backend-url}/v1/chat/completions`。修改 Agent 地址后，需重启后端：

```bash
cd /root/zyj/mojing-project/ruoyi-vue-pro
./scripts/restart.sh --skip-build dev
```

### 构建失败排查

若构建时 `apt-get` 报 **502 Bad Gateway**，通常是 Docker 客户端配置了 HTTP 代理（如 `172.17.0.1:7890`）导致。本项目已在 `Dockerfile` 与 `docker-compose.yml` 的 build 阶段禁用代理并使用阿里云镜像源，一般可直接 `./script/docker_agent.sh deploy`。

手动构建也可：

```bash
docker compose -p simpleclaw build app
docker compose -p simpleclaw up -d
```

### 更新代码后重新部署

```bash
git pull
./script/docker_agent.sh deploy
```

`deploy` 会先构建镜像，**构建成功后再切换容器**，避免构建失败导致服务中断。
