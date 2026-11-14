# `internal/tasks` 模块文档（后台长任务查询、用户取消/重试与卡片关闭）

> 对应源码：[handler.go](file:///home/yang/mojing/mojing-backend/internal/tasks/handler.go)、[model.go](file:///home/yang/mojing/mojing-backend/internal/tasks/model.go)、[store.go](file:///home/yang/mojing/mojing-backend/internal/tasks/store.go)

---

## 1. 模块职责与架构图

`internal/tasks` 为微信小程序提供异步长任务（深度报告、测肤等）的查询与交互操作接口，并负责代理用户旅程事件到 `mojing_agent`。当用户点击卡片上的 `retry`、`cancel` 或 `dismiss` 时，协调数据库状态、Agent 内部接口与 Centrifugo 多端同步。

```mermaid
flowchart LR
    MiniApp["微信小程序<br/>/api/mojing/tasks/*"] --> TaskSvc["tasks.Service"]
    TaskSvc -->|"查询/更新 card_json"| TaskStore["tasks.store<br/>backend_tasks / chat_messages"]
    TaskSvc -->|"retry / cancel / journey"| AgentCli["agent.Client<br/>(Bearer 内部鉴权)"]
    TaskSvc -->|"操作成功后广播"| PushPub["push.Publisher<br/>Centrifugo task.changed"]
```

---

## 2. 核心流程时序图

```mermaid
sequenceDiagram
    autonumber
    participant MiniApp as 微信小程序
    participant TaskSvc as tasks.Service
    participant TaskStore as tasks.store(PG)
    participant AgentCli as agent.Client
    participant PushSvc as push.Publisher

    MiniApp->>TaskSvc: POST /tasks/:task_id/:action (retry | cancel | dismiss)
    TaskSvc->>TaskStore: 校验任务存在且属于当前 auth.Current(c).UserID
    alt action == "dismiss"
        TaskSvc->>TaskStore: 将 backend_tasks.card_json 标记 dismissed=true 并递增 revision
        TaskSvc->>PushSvc: 推送 task.changed 同步关闭其他端卡片
    else action == "retry" 或 "cancel"
        TaskSvc->>AgentCli: 转发重试或取消指令到 mojing_agent
        AgentCli-->>TaskSvc: 返回处理结果
        TaskSvc->>PushSvc: 推送状态变更通知
    end
    TaskSvc-->>MiniApp: AppJSON 返回最新任务视图
```

---

## 3. 文件与组件清单

| 文件 | 核心符号 | 核心职责 |
| :--- | :--- | :--- |
| [handler.go](file:///home/yang/mojing/mojing-backend/internal/tasks/handler.go) | `Service`, `New`, `Register`, `RegisterJourney`, `list`, `detail`, `result`, `action`, `journeyEvent` | 挂载 `/tasks/*` 与 `/agent/journey/event` 路由并编排任务操作 |
| [model.go](file:///home/yang/mojing/mojing-backend/internal/tasks/model.go) | 任务列表/详情/结果响应 DTO 与时间格式化 | 按 `loc`（`Asia/Shanghai`）格式化任务时间戳给小程序 |
| [store.go](file:///home/yang/mojing/mojing-backend/internal/tasks/store.go) | `store` 结构体及 PostgreSQL 查询/更新语句 | 执行归属权过滤查询、结果读取与卡片 `dismissed` 乐观更新 |

---

## 4. 结构体 / 类与字段参数详解

### `Service`（[handler.go](file:///home/yang/mojing/mojing-backend/internal/tasks/handler.go#L21-L32)）

| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `store` | `store` | 封装 `backend.backend_tasks` 与 `backend.chat_messages` 数据访问 |
| `agent` | `*agent.Client` | 调用 `mojing_agent` 执行重试、取消和旅程事件上报 |
| `push` | `push.Publisher` | 通知用户其他会话/终端刷新任务卡片（可为 `nil`） |
| `loc` | `*time.Location` | 默认 `Asia/Shanghai`，统一输出人类可读本地时间 |

---

## 5. 核心函数与方法逐一剖析

1. **`Register` & `RegisterJourney`** ([handler.go](file:///home/yang/mojing/mojing-backend/internal/tasks/handler.go#L40-L50))
   - 挂载 `GET /tasks`、`GET /tasks/:task_id`、`GET /tasks/:task_id/result`、`POST /tasks/:task_id/:action` 以及 `/api/agent/journey/event`。
2. **卡片 `dismissed` 与乐观版本号联动**
   - 当用户关闭失败卡片后，`tasks.store` 写入 `dismissed=true` 并递增 `revision`；后续 `status.Store.updateTask` 检测到 `dismissed=true` 且非终态 `result` 卡片时，会尊重用户选择不再重新弹出中间进度卡。

---

## 6. 设计原则与架构思路

- **用户意图优先（Dismiss Guard）**：用户手动划掉/关闭的失败任务卡片不会被后台迟到的普通状态事件再次顶出来打扰，只有明确生成了新 `result` 卡片时才重新展示。

---

## 7. 生产防坑指南

1. **越权访问防护**：所有 `/tasks/:task_id/*` 接口必须同时以 `task_id = $1 AND user_id = $2` 过滤，防止枚举他人 `task_id` 偷看测肤/深度报告结果。

---

## 8. 高频面试八股关联

- **乐观锁版本号（`revision`）与前端状态合并**：多端推送与页面轮询并发到达时，前端只接受 `revision` 严格大于本地缓存的卡片更新，避免旧快照覆盖新状态。
