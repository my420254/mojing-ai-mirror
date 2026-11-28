# `internal/dialogue` 模块文档（硬件语音对话 Kafka 异步消费与归属安全闸门）

> 对应源码：[worker.go](file:///home/yang/mojing/mojing-backend/internal/dialogue/worker.go)

---

## 1. 模块职责与架构图

`internal/dialogue` 运行在 `cmd/mojing-worker` 进程中，消费 `mojing_agent` 写入 Kafka 的硬件语音对话实时事件（`hardware_dialogue.chunk` 流式分片与 `hardware_dialogue.changed` 落库变更通知），在严格核验设备当前活跃主人未发生解绑/转绑漂移后，通过 Centrifugo 实时转发至小程序用户的 `messages` 频道。

```mermaid
flowchart LR
    AgentPy["mojing_agent"] -->|"Kafka: hardware_dialogue.*"| MqConsumer["mq.Consumer"]
    MqConsumer --> DlgWorker["dialogue.Worker"]
    DlgWorker -->|"查当前活跃绑定"| BindDB["PostgreSQL<br/>user_device_bindings"]
    BindDB -->|"已解绑 / owner 或 binding_id 漂移"| DropStale["静默丢弃过期事件<br/>防止隐私泄露给新主人"]
    BindDB -->|"归属校验通过"| PushPub["push.Publisher<br/>推送 user:<uid>:messages"]
```

---

## 2. 核心流程时序图

```mermaid
sequenceDiagram
    autonumber
    participant KafkaBroker as Kafka集群
    participant DlgW as dialogue.Worker
    participant PgDB as PostgreSQL(bindings)
    participant PushSvc as push.Publisher
    participant MiniApp as 微信小程序

    KafkaBroker-->>DlgW: 投递 hardware_dialogue.chunk 或 .changed 信封
    DlgW->>DlgW: 兼容提取顶层与 payload 内的 user_id/device_id/binding_id
    DlgW->>PgDB: 查询设备当前 status='active' 的绑定主人与 binding_id
    alt 设备已解绑 或 owner_user_id/binding_id 不匹配
        DlgW-->>KafkaBroker: 安全丢弃并提交 Offset（防跨主人隐私泄露）
    else 归属完全匹配
        DlgW->>PushSvc: 推送分片或 changed(sync_path=/api/mojing/messages/sync)
        PushSvc-->>MiniApp: WebSocket 实时更新魔镜对话记录页
    end
```

---

## 3. 文件与组件清单

| 组件 / 符号 | 类型 | 位置 | 核心职责 |
| :--- | :--- | :--- | :--- |
| `changedEvent` / `chunkEvent` | 常量 | [worker.go](file:///home/yang/mojing/mojing-backend/internal/dialogue/worker.go#L28-L30) | 区分全量变更通知（`hardware_dialogue.changed`）与流式增量分片（`hardware_dialogue.chunk`） |
| `syncPath` | 常量 (`"/api/mojing/messages/sync"`) | [worker.go](file:///home/yang/mojing/mojing-backend/internal/dialogue/worker.go#L32) | 告知小程序收到 `changed` 后调用的同步接口路径 |
| `envelope` | 结构体 | [worker.go](file:///home/yang/mojing/mojing-backend/internal/dialogue/worker.go#L38-L60+) | 兼容解析顶层与 `payload` 内嵌套的元数据及语音文本分片 |
| `Worker` | 核心消费者 | [worker.go](file:///home/yang/mojing/mojing-backend/internal/dialogue/worker.go) | 消费 Kafka 消息、执行设备归属二次核验并触发实时推送 |

---

## 4. 结构体 / 类与字段参数详解

### `envelope` 关键字段（[worker.go](file:///home/yang/mojing/mojing-backend/internal/dialogue/worker.go#L38-L60+)）

| 字段 | 说明 |
| :--- | :--- |
| `EventType` | `hardware_dialogue.chunk` 或 `hardware_dialogue.changed` |
| `OwnerUserID` / `BindingID` | 事件产生瞬间设备的主人 ID 与绑定记录 ID，用于消费端二次防漂移比对 |
| `Payload.Text` / `UserText` / `Seq` / `Final` | 流式分片文本、用户原话、分片序号与是否完结标记 |

---

## 5. 核心函数与方法逐一剖析

1. **所有权漂移校验（Ownership & Binding Guard）**
   - 设备可能在语音回答生成到一半时被原主人解绑，甚至迅速被新主人扫码绑定。`dialogue.Worker` 在消费 Kafka 异步消息时重新查库确认当前活跃主人与 `binding_id` 仍与事件一致，一旦漂移立即拦截丢弃，绝不把前任主人的语音对话推给新主人。
2. **顶层/嵌套字段兼容取值**
   - 通过 `first(...)` 同时兼容上游不同版本把 `user_id`/`session_id`/`binding_id` 放在信封顶层或 `payload` 内的差异。

---

## 6. 设计原则与架构思路

- **消费端二次鉴权（Zero-Trust Async Gate）**：异步消息队列天生存在延迟，事件入队时的权限状态在出队消费时可能已过期，因此涉及隐私推送的消费者必须在投递前二次核验实时绑定状态。

---

## 7. 生产防坑指南

1. **设备转绑隐私串号风险**：如果没有 `binding_id` 校验，即使用户 A 解绑后又自己重新绑定或设备转给用户 B，Kafka 中积压的旧对话分片就会在重新连接后错误弹窗；带上单次绑定生命周期 `binding_id` 可 100% 精准隔离。

---

## 8. 高频面试八股关联

- **异步消息延迟导致的权限失效（TOCTOU）**：Time-of-Check to Time-of-Use 不仅存在于并发锁，也存在于“生产者检查权限 -> MQ 排队 -> 消费者实际投递”之间的时间窗口。
