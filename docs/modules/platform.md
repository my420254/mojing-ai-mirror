# `internal/platform` 模块文档（日志、PostgreSQL 连接池与 Redis 客户端）

> 对应源码：[log.go](file:///home/yang/mojing/mojing-backend/internal/platform/log.go)、[postgres.go](file:///home/yang/mojing/mojing-backend/internal/platform/postgres.go)、[redis.go](file:///home/yang/mojing/mojing-backend/internal/platform/redis.go)

---

## 1. 模块职责与架构图

`internal/platform` 封装进程级共享基础设施原语，保证整个服务进程只维护唯一一套 PostgreSQL 连接池、唯一一个 Redis 客户端和统一的结构化 JSON 日志器，并在每条日志中自动携带 `trace_id`。

```mermaid
flowchart LR
    MainProc["cmd/mojing-server<br/>cmd/mojing-worker"] --> Logger["NewLogger(os.Stdout)<br/>slog + slog-context JSON"]
    MainProc --> PgPool["NewPostgres(ctx, cfg)<br/>pgxpool.Pool (MaxConns=8)"]
    MainProc --> RedisCli["NewRedis(ctx, cfg)<br/>go-redis.Client (2s IO超时)"]
    TraceCtx["WithTraceID(ctx, traceID)"] -->|"注入 context + slogctx"| Logger
    PgPool -->|"InTx(ctx, pool, fn)"| BizStores["各业务 Store 事务"]
```

---

## 2. 核心流程时序图

```mermaid
sequenceDiagram
    autonumber
    participant Boot as 进程启动/请求中间件
    participant PlatLog as platform.log
    participant PlatPG as platform.postgres
    participant PlatRedis as platform.redis
    participant DBBackend as Postgres/Redis实例

    Boot->>PlatLog: NewLogger(os.Stdout) 创建 slogctx JSON 日志器
    Boot->>PlatPG: NewPostgres(ctx, cfg)
    PlatPG->>DBBackend: pgxpool.NewWithConfig + Ping(3s超时)
    DBBackend-->>PlatPG: Pong 成功（失败则 Close 并报错）
    Boot->>PlatRedis: NewRedis(ctx, cfg)
    PlatRedis->>DBBackend: NewClient(2s超时) + Ping(3s超时)
    DBBackend-->>PlatRedis: Pong 成功（失败则 Close 并报错）

    Note over Boot,DBBackend: 请求级链路追踪与事务封装
    Boot->>PlatLog: WithTraceID(ctx, traceID)
    PlatPG->>DBBackend: InTx(ctx, pool, fn) -> pgx.BeginFunc
    alt fn 返回 nil
        PlatPG->>DBBackend: 自动 COMMIT
    else fn 返回 error 或 panic
        PlatPG->>DBBackend: 自动 ROLLBACK（panic 继续传播）
    end
```

---

## 3. 文件与组件清单

| 文件 | 核心符号 | 核心职责 |
| :--- | :--- | :--- |
| [log.go](file:///home/yang/mojing/mojing-backend/internal/platform/log.go) | `WithTraceID`, `TraceID`, `NewLogger` | 将 `trace_id` 写入 `context.Context` 并通过 `slogctx` 自动注入 JSON 日志字段 |
| [postgres.go](file:///home/yang/mojing/mojing-backend/internal/platform/postgres.go) | `NewPostgres`, `InTx` | 创建进程唯一 `pgxpool.Pool`（Fail-Fast 探活）与安全事务模板 `InTx` |
| [redis.go](file:///home/yang/mojing/mojing-backend/internal/platform/redis.go) | `NewRedis` | 创建进程唯一 `go-redis` 客户端（2s 读写连接超时 + 3s 启动 Ping） |

---

## 4. 结构体 / 类与字段参数详解

### 连接池与超时关键配置

| 组件 | 参数 | 值 | 作用 |
| :--- | :--- | :--- | :--- |
| `pgxpool.Config` | `MaxConns` | `cfg.MaxConns`（默认 8） | 限制单进程最大并发物理连接，防止多副本打爆 DB `max_connections` |
| `pgxpool.Config` | `MaxConnLifetime` | `1h` | 定期平滑轮换连接，规避云数据库主从切换后长连接失效 |
| `pgxpool.Config` | `MaxConnIdleTime` | `30m` | 回收长期空闲连接 |
| `pgxpool.Config` | `HealthCheckPeriod` | `1m` | 后台每分钟巡检空闲连接，提前清理半开连接 |
| `redis.Options` | `DialTimeout`/`ReadTimeout`/`WriteTimeout` | `2s` | 防止 Redis 抖动无限期阻塞上游 HTTP/Worker 协程 |

---

## 5. 核心函数与方法逐一剖析

1. **`WithTraceID` & `TraceID`** ([log.go](file:///home/yang/mojing/mojing-backend/internal/platform/log.go#L23-L31))
   - 使用私有空结构体 `type traceKey struct{}` 存值避免 context key 碰撞；同时调用 `slogctx.Prepend` 写入 `"trace_id"` 属性，使得业务代码只需传 `ctx` 给 `logger.InfoContext(ctx, ...)` 即可自动带出 `trace_id`。
2. **`NewPostgres` & `InTx`** ([postgres.go](file:///home/yang/mojing/mojing-backend/internal/platform/postgres.go#L17-L49))
   - `NewPostgres` 启动时用 `context.WithTimeout(ctx, 3*time.Second)` 做 `Ping`，失败立即 `pool.Close()` 避免泄漏。
   - `InTx` 直接委托 `pgx.BeginFunc`，内部自动处理 `Commit`、`Rollback` 以及 `panic` 时的安全回滚。
3. **`NewRedis`** ([redis.go](file:///home/yang/mojing/mojing-backend/internal/platform/redis.go#L16-L32))
   - 显式配置 2 秒 IO 超时与 3 秒启动 Ping，失败即关闭连接池返回错误。

---

## 6. 设计原则与架构思路

- **进程级单例注入（No Per-Request Pool）**：连接池创建成本极高，所有 Handler/Store 均通过依赖注入复用同一池实例。
- **Fail-Fast 启动探活**：数据库或 Redis 启动期不可达时立即终止进程，配合编排层（K8s/systemd）快速发现配置或网络故障。

---

## 7. 生产防坑指南

1. **禁止在请求路径 `NewPostgres` / `NewRedis`**：每次请求新建连接池会在高并发下瞬间耗尽文件描述符和数据库 `max_connections`。
2. **`InTx` 内切勿吞掉 error 或私自 Commit**：`pgx.BeginFunc` 严格依据回调返回值决定提交还是回滚。

---

## 8. 高频面试八股关联

- **Go `context.WithValue` Key 冲突防护**：使用非导出空结构体 `type key struct{}` 作为键类型，做到跨包零碰撞与零内存分配。
- **连接池参数调优（`MaxConnLifetime` vs `HealthCheckPeriod`）**：前者防云厂商 LB/主从切换残留陈旧路由，后者防防火墙静默断开 TCP 半开连接。
