# `internal/status` 模块文档（幂等任务状态消费、FOR UPDATE 状态机、静默重试与超时兜底）

> 对应源码：[record.go](file:///home/yang/mojing/mojing-backend/internal/status/record.go)、[decide.go](file:///home/yang/mojing/mojing-backend/internal/status/decide.go)、[store.go](file:///home/yang/mojing/mojing-backend/internal/status/store.go)、[notify.go](file:///home/yang/mojing/mojing-backend/internal/status/notify.go)、[worker.go](file:///home/yang/mojing/mojing-backend/internal/status/worker.go)、[failure.go](file:///home/yang/mojing/mojing-backend/internal/status/failure.go)

---

## 1. 模块职责与架构图

`internal/status` 是 `cmd/mojing-worker` 的核心引擎，负责消费 4 个下游业务域（测肤、护肤品库、深度报告、肌肤日记）的 Kafka 任务状态事件流：通过事务内幂等认领 + `SELECT ... FOR UPDATE` 行锁保护状态机单调推进 + 缺失结果引用自动降级 + 周期性卡死任务扫描与静默重试（Silent Retry）实现生产级长任务可靠性。

```mermaid
flowchart TB
    KafkaMsg["Kafka 状态事件<br/>accepted / progress / completed / failed"] --> Worker["status.Worker.Handle()"]
    Worker -->|"Record(ctx, record)"| StoreTx["status.Store (单事务 ACID)"]
    StoreTx -->|"1. ON CONFLICT 幂等认领"| ClaimTbl["backend.mq_consumed_messages"]
    ClaimTbl -->|"已 succeeded/ignored"| ReplayNoop["幂等重放直接跳过"]
    ClaimTbl -->|"processing"| LockTask["2. SELECT ... FOR UPDATE<br/>backend.backend_tasks"]
    LockTask -->|"decide() 防回退"| StateProj["3. 插入或更新任务 + 卡片 revision++"]
    StateProj -->|"终态"| NotifTbl["4. backend.notifications<br/>(dedupe_key 去重)"]
    Worker -->|"事务提交后"| PushPub["Centrifugo 推送 task.changed"]
    StuckScan["ScanStuck(olderThan)"] -->|"ListStuckTasks()"| WatchProbe["failure.go<br/>服务探测 + 静默重试状态机"]
```

---

## 2. 核心流程时序图

```mermaid
sequenceDiagram
    autonumber
    participant KafkaBroker as Kafka集群
    participant StatusW as status.Worker
    participant StorePG as status.Store(Postgres事务)
    participant PushSvc as push.Publisher
    participant AgentCli as TaskAgent(mojing_agent)

    Note over KafkaBroker,AgentCli: 阶段一：状态事件幂等消费与状态机投影
    KafkaBroker-->>StatusW: 投递状态事件 (msg_id, idempotency_key, task_id, status, sequence)
    StatusW->>StorePG: Record(ctx, record) 开启事务
    StorePG->>StorePG: claim() INSERT ON CONFLICT (consumer_name, idempotency_key)
    alt claimStatus 为 succeeded 或 ignored
        StorePG-->>StatusW: 幂等重放直接返回 nil
    else 新消息或失败重试接管
        StorePG->>StorePG: lockTask() SELECT ... FOR UPDATE 锁定 task_id
        StorePG->>StorePG: decide() 校验非终态回退 & progress sequence 严格递增
        alt 允许投影
            StorePG->>StorePG: persistedStatus() 检查 completed 是否缺 result_id -> 缺则降级 failed
            StorePG->>StorePG: insertTask 或 updateTask (保护 dismissed=true, 递增 revision)
            opt 终态事件
                StorePG->>StorePG: insertNotification() (ON CONFLICT dedupe_key DO NOTHING)
            end
            StorePG->>StorePG: finish(claimID, "succeeded") 提交事务
        else 乱序/过期事件
            StorePG->>StorePG: finish(claimID, "ignored", reason) 提交事务
        end
        StatusW->>PushSvc: 推送实时状态变更到小程序
    end

    Note over KafkaBroker,AgentCli: 阶段二：卡死任务扫描与静默重试 (ScanStuck)
    StatusW->>StorePG: ListStuckTasks(olderThan)
    StatusW->>StatusW: 探测下游服务健康态 + 查询 ServiceState
    alt 首次/未达重试上限且非 Shadow
        StatusW->>StorePG: RememberNextState() + SilenceFailure(dismissed=true)
        StatusW->>AgentCli: 触发衍生新 taskID 静默重试
    else 重试耗尽
        StatusW->>KafkaBroker: 回写最终 failed 事件向用户展示失败卡片
    end
```

---

## 3. 文件与组件清单

| 文件 | 核心符号 | 核心职责 |
| :--- | :--- | :--- |
| [record.go](file:///home/yang/mojing/mojing-backend/internal/status/record.go) | `Record`, 原始 Kafka JSON 信封解析与字段映射 | 将异构事件信封标准化为内部 `Record` 结构 |
| [decide.go](file:///home/yang/mojing/mojing-backend/internal/status/decide.go) | `decide()`, `persistedStatus()`, `transitionDecision` | 状态机单调防回退、进度序号比较与缺失 `result_id` 自动降级 |
| [notify.go](file:///home/yang/mojing/mojing-backend/internal/status/notify.go) | `insertNotification()` | 终态任务写入用户通知表（`ON CONFLICT dedupe_key DO NOTHING` 幂等去重） |
| [store.go](file:///home/yang/mojing/mojing-backend/internal/status/store.go) | `Store`, `Record()`, `claim()`, `lockTask()`, `ServiceState()`, `RememberNextState()`, `SilenceFailure()`, `ListStuckTasks()`, `LatestRequested()` | 全链路事务落库、幂等认领、卡片更新与卡死查询 |
| [worker.go](file:///home/yang/mojing/mojing-backend/internal/status/worker.go) | `Worker`, `Deps`, `NewWorker`, 消息消费入口与推送协同 | 串联事件过滤、落库、Centrifugo 推送与 `ScanStuck` |
| [failure.go](file:///home/yang/mojing/mojing-backend/internal/status/failure.go) | `failureStore`, `watch`, `serviceState`, `parseServiceState`, `nextRetryTaskID` | 下游健康探活、跨重试轮次失败计数与静默重试状态机 |

---

## 4. 结构体 / 类与字段参数详解

### `Store`（[store.go](file:///home/yang/mojing/mojing-backend/internal/status/store.go#L20-L27)）

| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `DB` | `*pgxpool.Pool` | 数据库连接池 |
| `ConsumerName` | `string` | 幂等表 `mq_consumed_messages` 的 `(consumer_name, idempotency_key)` 联合键之一 |
| `ConsumerGroup` | `string` | Kafka 消费者组名 |
| `ServiceDomain` | `string` | 业务域（如 `deep_research`、`skin_diary`、`skinvault`） |
| `TaskType` / `DisplayName` | `string` | 任务类型与展示标题前缀 |

---

## 5. 核心函数与方法逐一剖析

1. **`Store.Record` & `claim` & `lockTask`** ([store.go](file:///home/yang/mojing/mojing-backend/internal/status/store.go#L60-L204))
   - **事务前预计算**：`normalize()` 在开启事务前完成必填校验、JSON 快照检查与卡片构建，最大程度压缩数据库行锁持有时间。
   - **幂等锁 + 任务行锁双保险**：先通过 `mq_consumed_messages` 唯一约束拦截同一 `idempotency_key` 的重放；再对 `backend_tasks` 执行 `SELECT ... FOR UPDATE` 串行化同一 `task_id` 的并发状态事件。
2. **`decide(record, existing)`** ([store.go](file:///home/yang/mojing/mojing-backend/internal/status/store.go#L301-L318))
   - 四条单调性铁律：终态（`completed`/`failed`/`cancelled`）不可逆；`requested` 不覆盖非 `requested`；`accepted` 不覆盖更靠后状态；`progress` 若携带 `Sequence`，必须严格大于已有 `Sequence`。
3. **`persistedStatus(r)`** ([store.go](file:///home/yang/mojing/mojing-backend/internal/status/store.go#L320-L334))
   - 兜底校验：如果下游宣称 `completed` 但没有任何 `content_id`/`business_ref_id`/`result_id`，强制降级为 `failed`（错误码 `RESULT_REF_MISSING`，`retryable=true`），防止用户点击结果卡跳转到空白页面。

---

## 6. 设计原则与架构思路

- **单调状态机 + 悲观行锁**：Kafka 多分区或重试可能导致同一任务的状态事件微秒级并发或乱序到达，`FOR UPDATE` + `decide()` 从根源杜绝“已完成被迟到的进行中覆盖”的经典分布式状态错乱。
- **静默重试无感自愈**：当某任务超时卡死且次数未达上限时，通过 `SilenceFailure` 隐去中间失败卡片并由 `RememberNextState` 派生新任务重试，用户端无感知直到最终成功或真正耗尽重试。

---

## 7. 生产防坑指南

1. **事务内先锁表顺序固定**：严格按照 `claim(mq_consumed_messages) -> lockTask(backend_tasks) -> insertNotification(notifications)` 固定加锁顺序，消除并发死锁风险。
2. **用户关闭卡片保护**：`updateTask` 的 SQL `CASE` 语句明确判断若 `card_json->>'dismissed' = 'true'` 且新卡片不是 `result` 终态结果卡，则保留原 `card_json`，绝不骚扰已关闭卡片的用户。

---

## 8. 高频面试八股关联

- **基于数据库唯一约束与悲观锁的幂等消费方案**：如何用 `INSERT ... ON CONFLICT` + `SELECT ... FOR UPDATE` 实现分布式消息队列的精确一次状态投影。
- **状态机防乱序（Out-of-Order Events）**：通过单调版本号（`Sequence`）和状态迁移有向无环图（DAG）拦截迟到旧消息。
