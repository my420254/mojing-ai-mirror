# `internal/agentforward` 模块文档（火山 RTC Custom LLM 到 Agent 的 SSE 透传网关）

> 对应源码：[handler.go](file:///home/yang/mojing/mojing-backend/internal/agentforward/handler.go)

---

## 1. 模块职责与架构图

`internal/agentforward` 是硬件魔镜语音链路（火山引擎 RTC Custom LLM 回调及虚拟魔镜 `gateway` 接入模式）的协议适配器网关。它接收 OpenAI Chat Completions 兼容请求，将其翻译为 `mojing_agent` 标准 `/agent/ingress` 载荷（提取 `device_id` 构造 `main:{device_id}` 会话键、保留或原子生成 `forward_seq`），并以 4KB 零缓冲块实时 `Flush` 透传 SSE 切片。

```mermaid
flowchart LR
    VolcRTC["火山引擎 RTC / 虚拟魔镜<br/>OpenAI Chat Completions JSON"] -->|"POST /agent/forward/v1/chat/completions"| Limit4MB["io.LimitReader<br/>4 MiB 请求体保护"]
    Limit4MB --> Translate["协议翻译器<br/>OpenAI -> /agent/ingress"]
    Translate -->|"保留或 seq.Add(1)"| ForwardSeq["单调 forward_seq + main:{device_id}"]
    ForwardSeq -->|"context.WithoutCancel + traceparent"| UpAgent["mojing_agent /agent/ingress"]
    UpAgent --> StatusCheck{"校验 HTTP 2xx"}
    StatusCheck -->|"非 2xx 错误"| ErrJSON["透传 JSON 错误状态码<br/>(不写 SSE 头)"]
    StatusCheck -->|"2xx 成功"| SseProxy["写入 text/event-stream 头<br/>4KB 循环 Read + http.Flusher"]
```

---

## 2. 核心流程时序图

```mermaid
sequenceDiagram
    autonumber
    participant Caller as 火山RTC/虚拟魔镜
    participant FwdH as agentforward.Handler
    participant AgentPy as mojing_agent

    Caller->>FwdH: POST /agent/forward/v1/chat/completions (OpenAI JSON)
    FwdH->>FwdH: io.LimitReader 读取请求体（上限 4 MiB）
    FwdH->>FwdH: 翻译请求体（提取 device_id, 保留或原子自增 forward_seq）
    FwdH->>FwdH: context.WithoutCancel 脱离 10s 短超时 + 生成 traceparent
    FwdH->>AgentPy: POST /agent/ingress (透传流式请求)
    AgentPy-->>FwdH: 返回 HTTP 响应头
    alt 上游状态码 >= 300 (如 409 乱序 / 502)
        FwdH-->>Caller: 直接返回上游 HTTP 状态码与 JSON 错误体
    else 上游状态码为 2xx
        FwdH->>FwdH: 写入 Content-Type: text/event-stream 等 SSE 响应头
        loop 4KB 缓冲区读取上游 resp.Body
            AgentPy-->>FwdH: SSE 数据块
            FwdH-->>Caller: c.Writer.Write() + flusher.Flush()
        end
    end
```

---

## 3. 文件与组件清单

| 组件 / 符号 | 类型 | 位置 | 核心职责 |
| :--- | :--- | :--- | :--- |
| `Handler` | 结构体 | [handler.go](file:///home/yang/mojing/mojing-backend/internal/agentforward/handler.go#L30-L37) | 持有 `cfg`、`client`（10m 超时连接池）和无锁原子序号 `seq atomic.Uint64` |
| `New` | 构造函数 | [handler.go](file:///home/yang/mojing/mojing-backend/internal/agentforward/handler.go#L40-L47) | 初始化 10 分钟流式 HTTP 客户端 |
| `Register` | 路由挂载 | [handler.go](file:///home/yang/mojing/mojing-backend/internal/agentforward/handler.go#L50-L56) | 默认挂载 `POST /agent/forward/v1/chat/completions` |
| `forward` | 核心处理器 | [handler.go](file:///home/yang/mojing/mojing-backend/internal/agentforward/handler.go#L64+) | 有界读体、协议翻译、上游状态码前置校验、SSE 实时 Flush 代理 |

---

## 4. 结构体 / 类与字段参数详解

### `Handler`（[handler.go](file:///home/yang/mojing/mojing-backend/internal/agentforward/handler.go#L30-L37)）

| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `cfg` | `config.Config` | 读取 `AgentBaseURL` |
| `client` | `*http.Client` | `Timeout: 10 * time.Minute`，跨请求复用 TCP 连接池 |
| `seq` | `atomic.Uint64` | 当上游未在 `custom.forward_seq` 传入单调序号时提供进程级原子递增兜底 |

---

## 5. 核心函数与方法逐一剖析

1. **`forward` 的响应头延迟写入机制** ([handler.go](file:///home/yang/mojing/mojing-backend/internal/agentforward/handler.go#L58-L80+))
   - **关键修复**：先读上游响应状态码，仅在 `200 <= status < 300` 时才设置 `Content-Type: text/event-stream`、`Cache-Control: no-cache`、`X-Accel-Buffering: no`；若上游返回 4xx/5xx（例如乱序拦截 `409` 或超时 `504`），直接保留 `application/json` 透传错误，防止客户端 SSE 解析器把报错 JSON 当成正常流卡死。
   - **写错误早退**：每次向 `c.Writer` 写入或 `Flush` 遇到客户端断连错误时立即退出读循环并关闭上游 `resp.Body`，第一时间释放上游 LLM 推理资源。

---

## 6. 设计原则与架构思路

- **零缓冲反向代理**：不等待整段响应完成，用 4KB 固定小缓冲区循环读取并立即 `Flush()`，把端侧首字延迟（TTFT）压到最低。
- **保留上游单调序号**：若硬件端（如 `virtual-mirror`）已分配了严格的 `custom.forward_seq`，网关原样透传而非覆盖，保证终端 Barge-In 序号语义端到端一致。

---

## 7. 生产防坑指南

1. **反向代理（Nginx/网关）缓冲陷阱**：SSE 必须携带 `X-Accel-Buffering: no` 和 `Cache-Control: no-cache`，否则 Nginx 会攒满缓冲区才一次性吐给客户端，彻底破坏流式 TTS 体验。
2. **非 2xx 错写成 `text/event-stream`**：如果在发起上游请求前就写了 SSE 响应头，上游报错 502/409 时客户端会收到 `200 text/event-stream` 包裹的错误体而无法触发 HTTP 错误重试。

---

## 8. 高频面试八股关联

- **HTTP Chunked 编码与 `http.Flusher`**：Go `net/http` 默认会对小块写操作做内部缓冲，调用 `c.Writer.(http.Flusher).Flush()` 会强制把当前缓冲立刻打包为 HTTP chunk 发送到内核 TCP 缓冲区。
- **`io.LimitReader` 防请求体内存放大**：相比直接 `io.ReadAll(req.Body)`，`io.LimitReader` 可防止恶意客户端发送数百 MB JSON 触发服务 OOM。
