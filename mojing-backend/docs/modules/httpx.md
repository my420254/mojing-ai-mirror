# `internal/httpx` 模块文档（HTTP 引擎、中间件链与统一响应信封）

> 对应源码：[app.go](file:///home/yang/mojing/mojing-backend/internal/httpx/app.go)、[bind.go](file:///home/yang/mojing/mojing-backend/internal/httpx/bind.go)、[envelope.go](file:///home/yang/mojing/mojing-backend/internal/httpx/envelope.go)、[middleware.go](file:///home/yang/mojing/mojing-backend/internal/httpx/middleware.go)、[router.go](file:///home/yang/mojing/mojing-backend/internal/httpx/router.go)

---

## 1. 模块职责与架构图

`internal/httpx` 构建了 `mojing-server` 的标准化 HTTP 运行时骨架：装配 Gin 引擎与固定顺序中间件链，暴露 `/health` 就绪探针与 `/metrics` Prometheus 端点，划分 `/api`（小程序与设备）和 `/internal/agent`（内部投影）两大路由组，并提供兼容旧版 HotGo 的 `AppJSON` / `AgentJSON` 统一响应信封与统一错误分类映射。

```mermaid
flowchart TB
    Req["入站 HTTP 请求"] --> TraceMW["Trace 中间件<br/>注入 trace_id"]
    TraceMW --> RecMW["CustomRecovery<br/>Panic 兜底 500"]
    RecMW --> PromMW["go-http-metrics<br/>按路由模板打点"]
    PromMW --> LogMW["AccessLog<br/>结构化访问日志"]
    LogMW --> CorsMW["CORS 白名单"]
    CorsMW --> TimeoutMW["Timeout 中间件<br/>长流 SSE/WS 豁免"]
    TimeoutMW --> RouteGroup{"路由分组"}
    RouteGroup -->|"/api/*"| AppEnv["AppJSON 信封<br/>恒 HTTP 200 + 业务 code"]
    RouteGroup -->|"/internal/agent/*"| AgentAuth["AgentProjection<br/>Bearer Token 校验"]
    AgentAuth --> AgentEnv["AgentJSON 信封<br/>标准 HTTP 状态码"]
```

---

## 2. 核心流程时序图

```mermaid
sequenceDiagram
    autonumber
    participant Client as 小程序/mojing_agent
    participant GinMW as httpx中间件流水线
    participant BizHandler as 业务Handler
    participant HealthEP as /health探针

    Client->>GinMW: 发送 HTTP 请求 (可选 X-Trace-ID)
    GinMW->>GinMW: Trace 注入或生成 trace_id 到 context
    GinMW->>GinMW: Timeout 设定 RequestTimeout（SSE/WS 跳过）
    GinMW->>BizHandler: 执行业务逻辑
    alt 小程序接口 (/api/*)
        BizHandler->>GinMW: AppJSON(c, data, err)
        alt err == nil
            GinMW-->>Client: HTTP 200 {"code":0, "message":"操作成功", "data":...}
        else err != nil
            GinMW-->>Client: HTTP 200 {"code":50/51/53/61/65/300/-1, "message":...}
        end
    else 内部接口 (/internal/agent/*)
        BizHandler->>GinMW: AgentJSON(c, data, err)
        GinMW-->>Client: 标准 HTTP 2xx/4xx/5xx JSON 响应
    end
```

---

## 3. 文件与组件清单

| 文件 | 核心符号 | 核心职责 |
| :--- | :--- | :--- |
| [router.go](file:///home/yang/mojing/mojing-backend/internal/httpx/router.go) | `Deps`, `Groups`, `NewEngine`, `health` | 初始化 Gin 引擎、中间件链、`/health`、`/metrics` 与 `Agent`/`API` 路由组 |
| [app.go](file:///home/yang/mojing/mojing-backend/internal/httpx/app.go) | `AppJSON`, `Validation`, `Business`, `appResponses` | 输出兼容 HotGo/GoFrame 的小程序信封（恒 HTTP 200 + 数字 `code`）与错误脱敏 |
| [envelope.go](file:///home/yang/mojing/mojing-backend/internal/httpx/envelope.go) | `Error`, `JSON`, `AgentJSON`, `Unauthorized`, `NotFound`, `Unavailable` 等 | 统一内部领域错误模型与标准 HTTP 状态码 JSON 响应 |
| [middleware.go](file:///home/yang/mojing/mojing-backend/internal/httpx/middleware.go) | `Trace`, `AccessLog`, `CORS`, `Timeout`, `AgentProjection` | 链路追踪、访问日志、跨域、短请求超时控制与内部 Bearer Token 常量时间校验 |
| [bind.go](file:///home/yang/mojing/mojing-backend/internal/httpx/bind.go) | 请求参数绑定与校验错误翻译辅助函数 | 将 Gin 绑定错误转为可读中文校验提示 |

---

## 4. 结构体 / 类与字段参数详解

### 小程序业务码映射（[app.go](file:///home/yang/mojing/mojing-backend/internal/httpx/app.go#L19-L36)）

| 常量 | 数值 | 对应领域错误 `Kind` | 前端行为 |
| :--- | :--- | :--- | :--- |
| `codeOK` | `0` | 成功 | 正常处理 `data` |
| `codeUncoded` | `-1` | 未归类 `INTERNAL_ERROR` | 统一展示 `concealedMessage`（`"操作失败，请稍后重试！~"`） |
| `codeInternal` | `50` | 已归类 `Internal Error` | 内部服务错误 |
| `codeValidationFailed` | `51` | `Validation Failed` | 表单/参数校验失败 |
| `codeInvalidParameter` | `53` | `Invalid Parameter` | 业务参数值非法 |
| `codeNotAuthorized` | `61` | `Not Authorized` | 小程序前端匹配 `61` 自动触发 Token 静默刷新 |
| `codeNotFound` | `65` | `Not Found` | 目标资源不存在 |
| `codeBusinessValidationFailed` | `300` | `Business Validation Failed` | 业务规则不允许 |

---

## 5. 核心函数与方法逐一剖析

1. **`NewEngine(d Deps)`** ([router.go](file:///home/yang/mojing/mojing-backend/internal/httpx/router.go#L72-L97))
   - 开启 `engine.ContextWithFallback = true` 并调用 `SetTrustedProxies(trustedProxyCIDRs())`（默认信任回环与内网 CIDR，支持 `MOJING_TRUSTED_PROXIES` 覆盖）。
   - 同时挂载 `/healthz`（存活探针）、`/readyz` 与 `/health`（深度就绪探针）和 `/metrics` Prometheus 端点；`httpMetrics` 包级单例按路由模板打点避免高基数爆炸。
2. **`AppJSON(c, data, err)`** ([app.go](file:///home/yang/mojing/mojing-backend/internal/httpx/app.go#L84-L133))
   - 在返回失败前通过 `appResponses` 指标记录 `(route, code)`：因为小程序接口恒返 HTTP 200，必须依靠该业务码指标而非 HTTP 5xx 来监控接口失败率。
   - 遇到未归类 `INTERNAL_ERROR` 时抹除原始报错细节，仅输出 `concealedMessage` 到响应体，同时把真实 `err` 写入结构化日志。
3. **`health(d Deps)`** ([router.go](file:///home/yang/mojing/mojing-backend/internal/httpx/router.go#L107-L130))
   - 带 3 秒超时的探活处理器：对非 nil 的 `d.DB` 与 `d.Redis` 执行 `Ping`，未配置依赖上报 `"not_configured"`，任一探测失败返回 `503 Service Unavailable`。

---

## 6. 设计原则与架构思路

- **契约零破坏兼容**：前端小程序沿用 HotGo 时代的 `code === 0` 与 `code === 61` 协议，`AppJSON` 在边缘层完成新领域错误到旧数字码的无痛翻译。
- **可观测性前置**：`Trace` 中间件永远排在链条第一位，确保后续 `CustomRecovery`、`AccessLog` 和业务层每一条日志都自动带有 `trace_id`。

---

## 7. 生产防坑指南

1. **Prometheus 高基数爆炸**：切勿使用原始 `c.Request.URL.Path` 作为 Metrics Label（包含大量随机 sessionId/deviceId），`ginmetrics` 必须使用路由模板。
2. **HTTP 200 掩盖业务告警**：监控 `/api/*` 健康度时，不能只看 HTTP 5xx 告警，必须同时监控 `mojing_app_responses_total{code!="0"}`。

---

## 8. 高频面试八股关联

- **Gin 中间件洋葱模型与 Panic Recovery**：`c.Next()` 前后分别处理前置拦截与后置统计；`CustomRecovery` 捕获未处理 panic 并配合 `c.AbortWithStatus` 阻断后续 Handler。
- **Prometheus 指标高基数（High Cardinality）问题**：Label 取值空间必须有界，严禁将 UserID、RequestID、未归一化的 URL Path 放进 Label。
