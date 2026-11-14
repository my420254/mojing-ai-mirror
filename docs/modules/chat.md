# `internal/chat` 模块文档（对话会话、SSE 消息流、卡片决策与硬件对话投影）

> 对应源码：[handler.go](file:///home/yang/mojing/mojing-backend/internal/chat/handler.go)、[sessions.go](file:///home/yang/mojing/mojing-backend/internal/chat/sessions.go)、[messages.go](file:///home/yang/mojing/mojing-backend/internal/chat/messages.go)、[send.go](file:///home/yang/mojing/mojing-backend/internal/chat/send.go)、[agent_handlers.go](file:///home/yang/mojing/mojing-backend/internal/chat/agent_handlers.go)、[agent_message_projection.go](file:///home/yang/mojing/mojing-backend/internal/chat/agent_message_projection.go)、[hardware.go](file:///home/yang/mojing/mojing-backend/internal/chat/hardware.go)、[hardware_dialogue_project.go](file:///home/yang/mojing/mojing-backend/internal/chat/hardware_dialogue_project.go)、[helpers.go](file:///home/yang/mojing/mojing-backend/internal/chat/helpers.go)

---

## 1. 模块职责与架构图

`internal/chat` 是 `mojing-backend` 的对话中枢，服务微信小程序会话管理、SSE 流式对话、交互卡片确认、`mojing_agent` 内部消息投影以及硬件魔镜语音对话按“2 小时静默窗口”自动分段聚合查询。

```mermaid
flowchart TB
    MiniApp["微信小程序<br/>/api/mojing/chat/*"] --> ChatHandler["chat.Handler"]
    AgentSvc["mojing_agent<br/>/internal/agent/*"] --> ChatHandler
    DeviceSvc["虚拟/物理魔镜<br/>DeviceHardwareDialogue"] --> ChatHandler
    ChatHandler -->|"1. 校验归属 & 幂等写入"| ChatDB["PostgreSQL<br/>chat_sessions / chat_messages"]
    ChatHandler -->|"2. 脱离 10s 短超时"| IngressCli["agent.IngressClient<br/>SSE 代理 (10m 超时)"]
    IngressCli -->|"Agent 未配置/异常"| LocalFallback["fallbackLocalStream<br/>本地兜底回执"]
    ChatHandler -->|"3. 流内 business_event"| CardProj["card.ProjectCard<br/>动态卡片投影"]
    ChatHandler -->|"4. 流结束通知"| PushPub["push.Publisher<br/>Centrifugo messages.changed"]
```

---

## 2. 核心流程时序图

```mermaid
sequenceDiagram
    autonumber
    participant MiniApp as 微信小程序
    participant ChatH as chat.sendMessage
    participant MediaH as media.Handler
    participant PgDB as PostgreSQL
    participant AgentCli as agent.IngressClient
    participant PushSvc as push.Publisher

    MiniApp->>ChatH: POST /chat/sessions/:session_id/send (JSON)
    ChatH->>PgDB: ensureChatSessionOwner(user_id, session_id)
    ChatH->>ChatH: context.WithoutCancel 脱离 10s 短超时，设 10m 流式超时
    opt 携带媒体资产
        ChatH->>MediaH: 生成供 Agent 读取的临时签名 DownloadURL
    end
    opt 携带 card_id + option_id
        ChatH->>PgDB: 事务内更新决策卡片状态（支持 30s 内幂等回放）
    end
    ChatH->>PgDB: 按 idempotency_key 幂等落库用户消息
    ChatH->>AgentCli: Stream(/agent/ingress) 开启 text/event-stream
    loop SSE 事件循环
        AgentCli-->>ChatH: content_delta / business_event / done
        ChatH-->>MiniApp: 实时 Flush SSE 事件块
    end
    ChatH->>PgDB: 按 :reply / :reply:{i} 幂等落库助手回复与卡片
    ChatH->>PushSvc: 异步推送 messages.changed
```

---

## 3. 文件与组件清单

| 文件 | 核心职责 |
| :--- | :--- |
| [handler.go](file:///home/yang/mojing/mojing-backend/internal/chat/handler.go) | 定义 `Handler` 依赖注入结构与 `/api/mojing/chat/*` 路由挂载 |
| [sessions.go](file:///home/yang/mojing/mojing-backend/internal/chat/sessions.go) | 会话创建、列表、删除与 `/boundary` 上下文边界重置 |
| [messages.go](file:///home/yang/mojing/mojing-backend/internal/chat/messages.go) | 历史消息分页查询与 `/messages/sync` 游标增量同步 |
| [send.go](file:///home/yang/mojing/mojing-backend/internal/chat/send.go) | SSE 核心发送全链路、决策卡片确认、幂等落库与本地降级流 |
| [agent_handlers.go](file:///home/yang/mojing/mojing-backend/internal/chat/agent_handlers.go) | `mojing_agent` 内部投影接口的路由与参数绑定 |
| [agent_message_projection.go](file:///home/yang/mojing/mojing-backend/internal/chat/agent_message_projection.go) | 将 Agent 推送的异步消息/卡片投影写入 `chat_messages` 并触发实时推送 |
| [hardware.go](file:///home/yang/mojing/mojing-backend/internal/chat/hardware.go) | 基于 PostgreSQL 窗口函数（`hardwareSegmentsCTE`）按 2 小时静默切分硬件对话分段 |
| [hardware_dialogue_project.go](file:///home/yang/mojing/mojing-backend/internal/chat/hardware_dialogue_project.go) | 硬件语音对话双向投影（与 `dialogue.Worker` 共享核心投影逻辑） |
| [helpers.go](file:///home/yang/mojing/mojing-backend/internal/chat/helpers.go) | 会话权限校验、媒体 URL 稳定化重写、SSE Flush 辅助工具 |

---

## 4. 结构体 / 类与字段参数详解

### `Handler`（[handler.go](file:///home/yang/mojing/mojing-backend/internal/chat/handler.go#L24-L39)）

| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `db` | `*pgxpool.Pool` | 会话与消息事务持久化 |
| `devices` | `*device.Handler` | 校验硬件绑定归属（`EnsureBound`）及设备身份解析 |
| `media` | `*media.Handler` | 解析资产并签发临时下载链接 |
| `ingress` | `*agent.IngressClient` | 可为未配置状态，此时自动降级到本地 `fallbackLocalStream` |
| `push` | `push.Publisher` | 推送 `messages.changed` 到微信小程序 |
| `stable` | `*media.Stable` | 把临时签名 URL 重写为持久 `/media/assets/:id` |

---

## 5. 核心函数与方法逐一剖析

1. **`sendMessage`** ([send.go](file:///home/yang/mojing/mojing-backend/internal/chat/send.go#L52-L80+))
   - **前置同步校验**：在写 `Content-Type: text/event-stream` 之前完成空消息校验和会话归属权校验，这样校验失败可直接通过 `httpx.AppJSON` 返回标准 JSON 业务码，不会卡在 SSE 头里。
   - **脱离 10s 短超时**：调用 `context.WithoutCancel(c.Request.Context())` 脱离 `httpx.Timeout` 的 10 秒限制，重新注入 `traceID` 并套上 10 分钟 `streamTimeout`。
   - **双重幂等写入**：用户消息使用客户端 `idempotency_key`，助手回复使用 `<idempotency_key>:reply` / `:reply:{i}`，确保网络抖动重传不产生重复气泡。
2. **`hardwareSegmentsCTE`（硬件对话分段查询）** ([hardware.go](file:///home/yang/mojing/mojing-backend/internal/chat/hardware.go))
   - 利用 PostgreSQL `LAG()` 与累加和窗口函数，在相邻两条硬件语音对话间隔超过 **2 小时** 时自动切分为独立段落，供小程序“魔镜语音记录”分页展示。

---

## 6. 设计原则与架构思路

- **先写后流 + 终态补写**：用户消息在发起 Agent 推理前即幂等落库，保证即使用户中途关闭页面，问题本身也已保存；Agent 回复在流结束后落库并触发 Centrifugo 推送多端同步。
- **优雅降级（Graceful Degradation）**：`IngressClient` 未配置或不可用时切换到 `fallbackLocalStream`，不让会话链路完全崩溃。

---

## 7. 生产防坑指南

1. **禁止在 `sendMessage` 中直接复用 `c.Request.Context()` 跑 SSE**：全局中间件 `httpx.Timeout` 会在 10 秒时 Cancel `c.Request.Context()`，若不 `context.WithoutCancel`，所有耗时超过 10 秒的专家推理/深度护肤回答都会在半路被掐断。
2. **SSE 响应头写入时机**：必须先过参数与权限校验再设置 `text/event-stream` 头并 Flush，否则一旦写出 200 SSE 头就再也无法返回 `AppJSON` 业务错误码。

---

## 8. 高频面试八股关联

- **SSE（Server-Sent Events） vs WebSocket**：单向流式文本吐出场景下 SSE 基于标准 HTTP、原生支持断点重连与文本增量透传，比 WebSocket 更轻量且穿透代理能力更强；双向通知则由 Centrifugo WebSocket 补充。
- **PostgreSQL 窗口函数会话切分（Sessionization）**：`LAG(created_at) OVER (PARTITION BY ... ORDER BY created_at)` 配合 `SUM(is_new_gap) OVER (...)` 是经典的 SQL 时序流切窗写法。
