# `internal/push` 模块文档（Centrifugo 实时推送客户端与统一信封）

> 对应源码：[centrifuge.go](file:///home/yang/mojing/mojing-backend/internal/push/centrifuge.go)

---

## 1. 模块职责与架构图

`internal/push` 是 `mojing-backend` 向微信小程序实时推送状态变更（`task.changed`、`notification.created`、`messages.changed`、`hardware_dialogue.chunk` 等）的统一出口，通过 HTTP Server API 调用 Centrifugo 网关广播至对应用户的私有频道。

```mermaid
flowchart LR
    Callers["调用方<br/>chat / device / tasks / status / dialogue"] -->|"Publisher 接口"| ClientOrLog{"Centrifugo 已配置?"}
    ClientOrLog -->|"是"| CentClient["push.Client (resty)<br/>POST /api/publish"]
    ClientOrLog -->|"否 / Shadow 模式"| LogPub["LogPublisher<br/>仅写结构化日志"]
    CentClient -->|"UserChannel(userID, scope)"| CentGW["Centrifugo 网关"]
    CentGW -->|"WebSocket 下发"| MiniApp["微信小程序"]
```

---

## 2. 核心流程时序图

```mermaid
sequenceDiagram
    autonumber
    participant BizMod as status/chat/dialogue
    participant PushCli as push.Client
    participant CentGW as Centrifugo_Server_API
    participant MiniApp as 微信小程序(WS)

    BizMod->>PushCli: Publish(ctx, Event/Message)
    PushCli->>PushCli: 拼装标准化用户频道与 HotGo 兼容信封
    PushCli->>CentGW: POST /api/publish (X-API-Key, JSON body)
    alt Centrifugo 返回成功
        CentGW-->>PushCli: 200 OK
        CentGW-->>MiniApp: WebSocket 推送到 user:<uid>:<scope> 频道
    else 网络抖动或超时
        PushCli->>PushCli: 记录 Prometheus 推送失败指标并按配置重试
    end
```

---

## 3. 文件与组件清单

| 组件 / 符号 | 类型 | 位置 | 核心职责 |
| :--- | :--- | :--- | :--- |
| `Message` | 结构体 | [centrifuge.go](file:///home/yang/mojing/mojing-backend/internal/push/centrifuge.go#L24-L37) | 承载目标 `Channel`、`TraceID`、`TaskID`、`EventType`、`Status` 与 JSON `Data` |
| `Event` | 结构体 | [centrifuge.go](file:///home/yang/mojing/mojing-backend/internal/push/centrifuge.go#L40-L57) | 标准化业务实时事件（`EventID` 供前端去重、`SourceType`/`SourceID`、`OccurredAt`） |
| `Publisher` | 接口 | [centrifuge.go](file:///home/yang/mojing/mojing-backend/internal/push/centrifuge.go#L60+) | 抽象发布能力，方便在关闭推送、Shadow 模式或单测时替换为 `LogPublisher` |

---

## 4. 结构体 / 类与字段参数详解

### `Event`（[centrifuge.go](file:///home/yang/mojing/mojing-backend/internal/push/centrifuge.go#L40-L57)）

| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `EventID` | `string` | 全局唯一事件 ID，供小程序端去重 |
| `EventType` | `string` | 如 `task.changed`、`messages.changed`、`hardware_dialogue.chunk` |
| `UserID` | `string` | 目标接收用户 UUID |
| `SourceType` / `SourceID` | `string` | 关联业务实体类型与主键（如 `task` / `chat_session`） |
| `TraceID` | `string` | 端到端全链路追踪 ID |

---

## 5. 核心函数与方法逐一剖析

1. **`Publisher` 接口多态设计**
   - 正式环境注入 `push.Client`（基于 `resty` 携带 `X-API-Key` 请求 Centrifugo `/api/publish`）；本地无 Centrifugo 或 `mojing-worker` Shadow 模式注入 `LogPublisher`（仅打印结构化日志或直接传 `nil` 安全跳过）。
2. **频道命名与信封兼容**
   - 严格沿用 HotGo 频道命名规范（如 `user:<uid>:tasks`、`user:<uid>:messages`）和外层 JSON 信封格式，实现小程序端零改动平滑接入。

---

## 6. 设计原则与架构思路

- **推送属于“通知提示”，非唯一真相源**：即使极端情况下 Centrifugo 推送丢失，数据库（`backend_tasks` / `chat_messages`）已持久化最新状态，小程序切换页面或下拉同步（`/messages/sync`）可兜底对齐。

---

## 7. 生产防坑指南

1. **推送超时不得阻断主业务事务**：调用 `Publisher` 应在数据库事务提交**之后**执行，且必须设短超时，不能因为 Centrifugo 不可用导致 Postgres 长事务回滚。
2. **前端幂等去重**：由于 Worker 重试可能触发同一 `EventID` 重复推送，前端需依据 `event_id` 或卡片 `revision` 做幂等渲染。

---

## 8. 高频面试八股关联

- **实时推送（Push）与增量拉取（Pull/Sync）结合架构**：WebSocket 推送负责低延迟触达（发 `changed` 信号或轻分片），REST 游标同步（`/messages/sync`）负责断网重连后的全量一致性兜底。
