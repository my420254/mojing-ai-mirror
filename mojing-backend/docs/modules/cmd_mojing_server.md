# `cmd/mojing-server` 模块文档（核心 HTTP API 与 MQTT 网关主进程）

> 对应源码：[main.go](file:///home/yang/mojing/mojing-backend/cmd/mojing-server/main.go)

---

## 1. 模块职责与架构图

`cmd/mojing-server` 是面向微信小程序端、硬件设备端和 `mojing_agent` 内部回调的主服务进程。它负责加载全量配置、初始化 Postgres / Redis / Cache / RateLimiter / Centrifugo 等进程级单例，按依赖顺序装配并挂载所有业务路由模块，并伴随拉起设备 MQTT 入站订阅后台协程。

```mermaid
flowchart TB
    MainProc["cmd/mojing-server<br/>main() / run()"] --> Infra["基础设施初始化<br/>Postgres + Redis + Cache + RateLimit"]
    MainProc --> HTTPServer["net/http.Server<br/>ReadHeaderTimeout=10s<br/>IdleTimeout=90s"]
    HTTPServer --> GinEngine["httpx.NewEngine<br/>/health + /metrics + 中间件链"]
    GinEngine --> GroupsAPI["/api/* 小程序与设备路由<br/>auth / chat / device / beauty..."]
    GinEngine --> GroupsAgent["/internal/agent/* 内部投影<br/>AgentProjection Bearer 鉴权"]
    MainProc -->|"独立协程 + panic recover"| MqttSub["devices.StartMQTTSubscriber(ctx)<br/>本地 MQTT 设备状态/回执入站"]
```

---

## 2. 核心流程时序图

```mermaid
sequenceDiagram
    autonumber
    participant OSProc as 操作系统/信号
    participant ServerMain as cmd/mojing-server
    participant Platform as Postgres/Redis/TOS
    participant BizMods as 业务模块装配(device/auth/chat...)
    participant MqttWorker as MQTT入站订阅协程
    participant HttpSrv as http.Server

    OSProc->>ServerMain: 启动进程，注册 SIGINT/SIGTERM 上下文
    ServerMain->>Platform: NewPostgres / NewRedis / cache.New / ratelimit.New
    ServerMain->>BizMods: 依次注入依赖并 Register(groups) 挂载路由
    ServerMain->>MqttWorker: go func() 启动 StartMQTTSubscriber(ctx)（含 recover 防护）
    ServerMain->>HttpSrv: ListenAndServe() 开始对外提供服务
    OSProc->>ServerMain: 发送 SIGTERM 优雅停机信号
    ServerMain->>ServerMain: cancel() 触发 ctx.Done()
    ServerMain->>MqttWorker: 最多等待 1s（mqttDone）收敛退出
    ServerMain->>HttpSrv: Shutdown(10s 超时) 等待在途请求结束
    ServerMain->>Platform: defer 关闭 Redis 与 Postgres 连接池
```

---

## 3. 文件与组件清单

| 组件 / 符号 | 类型 | 位置 | 核心职责 |
| :--- | :--- | :--- | :--- |
| `main` | 入口函数 | [main.go](file:///home/yang/mojing/mojing-backend/cmd/mojing-server/main.go#L43-L49) | 初始化 JSON Logger 并调用 `run(logger)`，失败返回退出码 1 |
| `run` | 装配与生命周期函数 | [main.go](file:///home/yang/mojing/mojing-backend/cmd/mojing-server/main.go#L51-L216) | 信号监听、依赖装配、路由挂载、MQTT 订阅启动、HTTP 服务与优雅关闭 |

---

## 4. 结构体 / 类与字段参数详解

### `http.Server` 关键超时设计

| 参数 | 值 | 作用与原因 |
| :--- | :--- | :--- |
| `Addr` | `cfg.HTTP.Addr`（默认 `127.0.0.1:8011`） | 服务监听地址 |
| `ReadHeaderTimeout` | `10 * time.Second` | 防止慢速 HTTP 头攻击（Slowloris）占用协程与句柄 |
| `WriteTimeout` | `0`（不设硬写超时） | 允许 `/chat/message/send` 等 SSE 流式响应与 WebSocket 长连接持续数分钟而不被底层连接误杀（普通短接口由 `httpx.Timeout` 中间件控制） |
| `IdleTimeout` | `90 * time.Second` | Keep-Alive 空闲复用连接最大存活时间 |

---

## 5. 核心函数与方法逐一剖析

1. **进程级依赖初始化** ([L51-L82](file:///home/yang/mojing/mojing-backend/cmd/mojing-server/main.go#L51-L82))
   - 通过 `signal.NotifyContext(context.Background(), syscall.SIGINT, syscall.SIGTERM)` 统一管理进程生命周期。
   - 初始化共享 `pgxpool.Pool`、`redis.Client`、`cache.Store`（带 DSN 隔离命名空间）、`ratelimit.Limiter`、`push.Client`（Centrifugo）、`media.NewTOS`（可选对象存储）。
2. **业务模块模块化挂载** ([L83-L162](file:///home/yang/mojing/mojing-backend/cmd/mojing-server/main.go#L83-L162))
   - 构造 `auth.Middleware`（`authn`）和 `device.Handler`（`devices`），再按依赖关系注册 `auth`、`behavior`、`media`、`chat`、`agentforward`、`device`、`license`、`rtc`、`firmware`、`vendor`、`volcrtc`、`realtime`、`tasks`、`skinanalysis`、`skincarecabinet`、`skindiary`、`skinphoto`、`deepreport`。
3. **MQTT 入站订阅并发安全与优雅退出** ([L164-L185](file:///home/yang/mojing/mojing-backend/cmd/mojing-server/main.go#L164-L185))
   - 使用 `mqttDone := make(chan struct{})` 配合 `defer close(mqttDone)` + `recover()` 保护后台订阅协程。
   - 在 `ctx.Done()` 触发后，先用最多 `1 * time.Second` 的 `select` 等待 `mqttDone`，随后执行 `srv.Shutdown(10s)`，确保在途 HTTP 请求与数据库事务平稳收尾。

---

## 6. 设计原则与架构思路

- **显式依赖注入（Wire-by-Hand）**：所有 Handler 与 Store 均在 `main.go` 显式构造并注入接口/池实例，不使用全局可变单态变量，既提升单元测试可替换性，也让启动依赖关系一目了然。
- **单向退出编排**：通过共享根 `ctx` 广播停机信号，配合分级超时等待（MQTT 1s + HTTP 10s），避免 Kubernetes `terminationGracePeriodSeconds` 到期前被强杀 `SIGKILL`。

---

## 7. 生产防坑指南

1. **切勿设置全局 `http.Server.WriteTimeout`**：本服务承载 SSE 对话流与 WebSocket 实时代理，若设置例如 10s 的 `WriteTimeout`，长流会在第 10 秒被 Go 标准库直接断开 TCP 连接。
2. **后台协程 Panic 防护**：`devices.StartMQTTSubscriber` 在独立 goroutine 中运行，如果不加 `defer recover()`，单次异常 panic 会直接拉垮整个 HTTP API 进程。

---

## 8. 高频面试八股关联

- **Go HTTP Server 优雅停机（Graceful Shutdown）**：`srv.Shutdown(ctx)` 会立即关闭监听端口阻止新连接进入，把空闲连接置为关闭，并等待活跃 HTTP 请求处理完成后返回。
- **Slowloris 防护与流式长连接权衡**：使用 `ReadHeaderTimeout` 防范慢速请求头攻击，同时用业务中间件层 `context.WithTimeout` 替代连接级 `WriteTimeout` 来保护 SSE 长流。
