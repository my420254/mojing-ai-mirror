# Mojing Backend

`mojing-backend` 是魔镜系统的 Go 业务后端与网关后置服务，基于 Go 1.24 + Gin + pgx/v5 + go-redis + Kafka 运行，负责小程序/硬件端 HTTP API、IoT 设备全生命周期与 MQTT 双向通信、`mojing_agent` 流式接入/投影、以及长任务状态与硬件对话 Kafka 消费。

- 模块源码精读索引：[docs/modules/README.md](./docs/modules/README.md)
- 架构决策记录：[docs/adr/](./docs/adr/)
- 编码与边界红线：[.agents/rules/go-backend.md](./.agents/rules/go-backend.md)

## 服务与端口

| 组件 | 入口 | 默认端口 | 核心职责 |
| :--- | :--- | :--- | :--- |
| Gateway (`deploy/gateway`) | Nginx | `:8000` | `/gateway/health` 探针，业务路由 `/api/mojing/*` 与 `/internal/agent/*` |
| API Server | `cmd/mojing-server/` | `:8011` | 小程序 `/api/*`、设备 `/internal/*`、Agent 投影回调 `/internal/agent/*`、本地 MQTT 订阅 |
| Async Worker | `cmd/mojing-worker/` | `:8012` | Kafka `status`/`dialogue` 消费、卡死任务扫描与 DLQ 投递、Ops `/health` `/metrics` |
| Schema Migrate | `cmd/mojing-migrate/` | — | 基于 `golang-migrate` 的独立 PostgreSQL 迁移 CLI（`up`/`version`/`force`） |

## 常用开发与验证命令

```bash
cd /home/yang/mojing/mojing-backend

# 1. 代码检查、静态分析与单元测试（含数据竞争检测）
gofmt -l .
go vet ./...
go test -race -count=1 ./...
bash scripts/check.sh

# 2. 本地重编译并平滑重启三端服务（gateway :8000 / server :8011 / worker :8012）
bash scripts/dev_stack.sh reload

# 3. 无代理健康探针
curl --noproxy '*' -m 3 -s -o /dev/null -w "%{http_code}\n" http://127.0.0.1:8000/gateway/health
curl --noproxy '*' -m 3 -s -o /dev/null -w "%{http_code}\n" http://127.0.0.1:8011/health
curl --noproxy '*' -m 3 -s -o /dev/null -w "%{http_code}\n" http://127.0.0.1:8012/health
```

## 目录结构

- `cmd/`：`mojing-server`、`mojing-worker`、`mojing-migrate` 三个独立可执行入口
- `internal/`：34 个业务与平台包（`httpx`、`agent`、`agentforward`、`device`、`dialogue`、`status`、`mq`、`skindiary`、`skincarecabinet`、`skinanalysis`、`deepreport`、`media`、`cache`、`ratelimit`、`dbutil` 等）
- `migrations/`：PostgreSQL 迁移 SQL 文件（已合入迁移只追加不改历史）
- `deploy/`：Nginx 网关配置、Prometheus / Grafana / 告警规则
- `scripts/`：开发启停（`dev_stack.sh`）、全量门禁（`check.sh`）与隔离集成测试（`test_integration.sh`）
