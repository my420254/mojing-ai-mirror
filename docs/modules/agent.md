# `internal/agent` 模块文档（Agent 流式对话接入、重试取消与指标追踪）

> 对应源码：[ingress.go](file:///home/yang/mojing/mojing-backend/internal/agent/ingress.go)、[retry.go](file:///home/yang/mojing/mojing-backend/internal/agent/retry.go)、[sse.go](file:///home/yang/mojing/mojing-backend/internal/agent/sse.go)、[metrics.go](file:///home/yang/mojing/mojing-backend/internal/agent/metrics.go)

---

## 1. 模块职责与架构图

`internal/agent` 封装了 `mojing-backend` 与 Python 智能体服务 `mojing_agent` 之间的全部内部通信客户端与监控原语：包括基于标准库 `http.Client` 的流式对话接入（`/agent/ingress`）、基于 `resty` 的短平快 JSON 调用（`/boundary`、任务重试/取消）、W3C `traceparent` 跨语言链路头生成以及精确 SSE 行解析器。

```mermaid
flowchart LR
    ChatMod["internal/chat"] -->|"Stream / RecordBoundary"| IngressCli["IngressClient"]
    TasksStatus["internal/tasks & status"] -->|"RetryTask / CancelTask"| ActionCli["Client (Bearer Token)"]
    IngressCli -->|"resty (10s, 64KB上限)"| BoundaryEP["POST /agent/sessions/:id/boundary"]
    IngressCli -->|"http.Client (10m) + traceparent"| IngressEP["POST /agent/ingress"]
    IngressEP -->|"bufio.Scanner SSE 流"| SseParser["sse.go 事件解析器"]
    SseParser -->|"Prometheus 耗时/状态打点"| AgentMetrics["metrics.go"]
```

---

## 2. 核心流程时序图

```mermaid
sequenceDiagram
    autonumber
    participant ChatH as chat.Handler
    participant Ingress as agent.IngressClient
    participant TraceGen as FormatTraceparent
    participant AgentPy as mojing_agent(FastAPI)
    participant SseRead as sse.go解析器

    ChatH->>Ingress: Stream(ctx, IngressReq)
    Ingress->>TraceGen: 由 traceID 确定性生成 W3C traceparent 头
    Ingress->>AgentPy: POST /agent/ingress (X-Tenant-Key, traceparent)
    AgentPy-->>Ingress: HTTP 200 text/event-stream
    loop 逐行扫描 SSE 帧
        Ingress->>SseRead: 读取 data: {...} 或 event: ...
        SseRead-->>ChatH: 回调分发 content_delta / business_event / error / done
    end
    Ingress->>Ingress: 记录请求耗时与终态 Prometheus 指标
```

---

## 3. 文件与组件清单

| 文件 | 核心符号 | 核心职责 |
| :--- | :--- | :--- |
| [ingress.go](file:///home/yang/mojing/mojing-backend/internal/agent/ingress.go) | `IngressClient`, `NewIngressClient`, `Configured`, `BoundaryReq`, `Stream`, `RecordBoundary`, `FormatTraceparent` | `mojing_agent` 对话流式接入、会话边界重置与跨服务 W3C Traceparent 生成 |
| [retry.go](file:///home/yang/mojing/mojing-backend/internal/agent/retry.go) | `Client`, `NewClient`, 任务重试/取消/状态回调方法 | 携带共享 `AgentProjectionToken` 调用 `mojing_agent` 内部控制端点 |
| [sse.go](file:///home/yang/mojing/mojing-backend/internal/agent/sse.go) | SSE 逐行扫描与事件结构体解析 | 安全处理超长 SSE 单行（扩容 `bufio.Scanner` 缓冲）与空行边界 |
| [metrics.go](file:///home/yang/mojing/mojing-backend/internal/agent/metrics.go) | Prometheus Counter / Histogram | 记录向 `mojing_agent` 发起调用的延迟分布、成功/错误/降级次数 |

---

## 4. 结构体 / 类与字段参数详解

### `IngressClient`（[ingress.go](file:///home/yang/mojing/mojing-backend/internal/agent/ingress.go#L36-L43)）

| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `baseURL` | `string` | `mojing_agent` 根地址（为空时 `Configured()` 返回 `false`） |
| `rest` | `*resty.Client` | 用于 `/boundary` 等短平快 JSON 接口，设 `10s` 超时与 `64 KiB` 响应上限 |
| `http` | `*http.Client` | 专用于 SSE 长流，默认 `10m` 超时（`defaultIngressTimeout`），避免框架自动缓冲 |

---

## 5. 核心函数与方法逐一剖析

1. **`NewIngressClient(baseURL, timeout)`** ([ingress.go](file:///home/yang/mojing/mojing-backend/internal/agent/ingress.go#L49-L67))
   - 双客户端分离：短平快 REST 用 `resty` 享受自动重试与 64 KiB 内存保护；SSE 长流用原生 `net/http` 手动读 `resp.Body` 保证首字节零缓冲即时到达。
2. **`FormatTraceparent`**
   - 从 Go `traceID` 确定性派生符合 W3C Trace Context 规范的 `00-<32位hex trace_id>-<16位hex span_id>-01`，让 Python FastAPI 服务与 Go 网关日志串联在同一条全链路追踪下。
3. **`sse.go` 缓冲区扩容**
   - 默认 `bufio.Scanner` 单行上限只有 64 KiB，当智能体一次性输出超长 JSON 卡片或大段 Markdown 时会触发 `bufio.ErrTooLong`；`sse.go` 显式调大 `Scanner.Buffer(...)` 上限避免流式解析中断。

---

## 6. 设计原则与架构思路

- **长短链路客户端分离**：避免把“短 JSON 接口的内存保护与快速超时”和“长 SSE 流式响应的 10 分钟不缓冲读取”混在同一个配置里。
- **跨语言可观测性对齐**：通过 `traceparent` + `X-Tenant-Key` 把 Go 的 `slog` 日志与 Python `mojing_agent` 的结构化日志无缝串接。

---

## 7. 生产防坑指南

1. **`bufio.Scanner` 默认 64KB 单行限制**：解析大模型/Agent SSE 返回的富文本或大 JSON 卡片时，如果不调 `scanner.Buffer(buf, maxCap)`，极易在生产环境中途报错断流。
2. **禁止在 SSE 响应上设置 `SetResponseBodyLimit`**：`resty` 的响应体限制会破坏流式读取或截断长回复，流式端点必须用原生 `http.Client`。

---

## 8. 高频面试八股关联

- **W3C Trace Context（`traceparent`）协议格式**：`version(00)-trace_id(16字节hex)-parent_id(8字节hex)-trace_flags(01)`，微服务跨语言分布式追踪的事实标准。
- **`http.Client.Timeout` 对流式响应的影响**：`http.Client.Timeout` 包含整个响应体读取完毕的时间，因此 SSE 客户端必须把超时设得足够长（10 分钟）或改用 `Transport.ResponseHeaderTimeout`。
