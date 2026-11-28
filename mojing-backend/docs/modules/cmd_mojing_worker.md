# `cmd/mojing-worker` 模块文档（异步 Kafka 消费、超时巡检与 DLQ 守护进程）

> 对应源码：[main.go](file:///home/yang/mojing/mojing-backend/cmd/mojing-worker/main.go)

---

## 1. 模块职责与架构图

`cmd/mojing-worker` 是 `mojing-backend` 的后台异步事件处理进程，负责消费 4 个外部服务任务状态 Kafka Topic、消费硬件端对话同步 Topic、周期性扫描超时卡死任务并触发静默重试或失败兜底，以及暴露独立的 `/health` 和 `/metrics` 运维端点。

```mermaid
flowchart TB
    WorkerMain["cmd/mojing-worker<br/>main() / run()"] --> OpsHTTP["运维 HTTP 服务<br/>127.0.0.1:8012<br/>/health + /metrics"]
    WorkerMain --> StatusLoops["4 路任务状态消费者<br/>status.Worker + mq.Consumer"]
    StatusLoops -->|"幂等落库 + 卡片投影"| PgDB["PostgreSQL"]
    StatusLoops -->|"实时通知前端"| Centrifugo["push.Client<br/>Centrifugo"]
    StatusLoops -->|"内部状态回传"| AgentSvc["mojing_agent"]
    StatusLoops -->|"毒丸/连续失败"| DLQ["Kafka DLQ 死信生产者"]
    WorkerMain --> DialogueLoop["硬件对话消费者<br/>dialogue.Worker"]
    DialogueLoop --> PgDB
    DialogueLoop --> Centrifugo
    WorkerMain --> StuckTicker["1 分钟定时巡检<br/>ScanStuck()"]
    StuckTicker --> StatusLoops
```

---

## 2. 核心流程时序图

```mermaid
sequenceDiagram
    autonumber
    participant KafkaBroker as Kafka集群
    participant MqConsumer as mq.Consumer
    participant StatusW as status.Worker
    participant PgDB as PostgreSQL
    participant Centrifugo as push.Client
    participant StuckLoop as ScanStuck定时巡检

    Note over KafkaBroker,StuckLoop: 阶段一：正常消费任务状态事件
    KafkaBroker-->>MqConsumer: 拉取消息 (ConsumerGroup)
    MqConsumer->>StatusW: Handle(ctx, msg)
    StatusW->>PgDB: Store.Record() 幂等认领 + FOR UPDATE 状态投影
    alt 非 Shadow 模式且需要推送
        StatusW->>Centrifugo: Publish 任务/结果卡片更新
        StatusW->>AgentSvc: 回传任务状态事件
    end
    alt 处理持续失败且非 Shadow 模式
        MqConsumer->>KafkaBroker: 投递到死信队列 DLQ (<topic>.dlq)
    end

    Note over KafkaBroker,StuckLoop: 阶段二：卡死任务兜底扫描（每 1 分钟）
    StuckLoop->>StatusW: ScanStuck(ctx, TaskTimeout)
    StatusW->>PgDB: ListStuckTasks(olderThan)
    alt 下游健康探测允许静默重试
        StatusW->>PgDB: RememberNextState() + SilenceFailure()
    else 达到失败阈值或非 Shadow 模式
        StatusW->>PgDB: 标记 failed 并推送失败卡片
    end
```

---

## 3. 文件与组件清单

| 组件 / 符号 | 类型 | 位置 | 核心职责 |
| :--- | :--- | :--- | :--- |
| `main` | 入口函数 | [main.go](file:///home/yang/mojing/mojing-backend/cmd/mojing-worker/main.go) | 初始化 Logger，按模式启动 Worker 并处理退出码 |
| `run` | 主编排函数 | [main.go](file:///home/yang/mojing/mojing-backend/cmd/mojing-worker/main.go) | 启动 PG、Kafka Client/DLQ、4 路状态 Worker、对话 Worker、巡检定时器与 `/health` |
| `healthHandler` | HTTP 处理器 | [main.go](file:///home/yang/mojing/mojing-backend/cmd/mojing-worker/main.go) | 探活 Postgres 并返回运行模式（`primary` / `shadow`） |

---

## 4. 结构体 / 类与字段参数详解

### 运行模式与关键运维参数

| 参数 / 环境变量 | 默认值 | 说明 |
| :--- | :--- | :--- |
| `MOJING_WORKER_MODE` | `primary` | `primary` 拥有正式消费者组并产生副作用；`shadow` 仅只读消费不写 DB/不推 Centrifugo/不发 DLQ |
| `MOJING_WORKER_HTTP_ADDR` | `127.0.0.1:8012` | Worker 专属运维端点监听地址，暴露 `/health` 和 `/metrics` |
| `MOJING_TASK_TIMEOUT` | `1h` | `ScanStuck` 扫描卡死任务的超时阈值 |
| `errgroup.WithContext` | 并发组 | 统一托管所有消费协程与 HTTP 服务，任一协程返回致命错误即触发全局 `ctx` 取消 |

---

## 5. 核心函数与方法逐一剖析

1. **DLQ 与 Shadow 模式隔离**
   - 当 `cfg.Shadow() == true` 时，显式传入 `nil` 给 `centrifuge`、`agent` 和 `dlq`，并把 Kafka `ConsumerGroup` 自动加上影子后缀，确保灰度调试绝不干扰线上正式流量。
2. **多消费者并发生命周期（`errgroup`）**
   - 为 `cfg.Consumers` 中每个业务域创建一个 `status.Worker`（含各自独立的 `status.Store`）和 `mq.Consumer`，再加上 `dialogue.Worker` 一起放入 `errgroup` 并发运行。
3. **1 分钟定时卡死巡检（`runStuckScanner`）**
   - 启动时先等待一个周期或按 `time.NewTicker(time.Minute)` 触发，依次对每个 `status.Worker` 调用 `ScanStuck(ctx, cfg.TaskTimeout)`。

---

## 6. 设计原则与架构思路

- **Primary / Shadow 双模灰度架构**：允许开发者在不影响线上消费者组偏移量和用户端推送的前提下，通过切换 `MOJING_WORKER_MODE=shadow` 旁路验证新代码逻辑。
- **消费与巡检同进程闭环**：把 Kafka 消费与卡死扫描放在同一 Worker 二进制中共享 `status.Store` 状态机，无需额外维护独立 CronJob。

---

## 7. 生产防坑指南

1. **Docker/本地环境暴露 `/metrics` 与 `/health`**：Worker 默认无 API 端口，通过独立的 `8012` 端口暴露 Prometheus 指标（消费延迟、DLQ 计数、重试次数）和就绪探针，K8s 部署时记得配置对应探针端口。
2. **退出时关闭 Kafka Client 与 DLQ Producer**：`defer dlq.Close()` 与 `defer kafkaClient.Close()` 保证退出前刷新缓冲区，避免丢失最后一批未提交的死信记录。

---

## 8. 高频面试八股关联

- **Kafka 消费者组重平衡（Rebalance）与幂等消费**：Kafka 保证 At-Least-Once 语义，重平衡可能导致重复投递，必须配合数据库唯一约束（`mq_consumed_messages`）实现 Exactly-Once 业务效果。
- **死信队列（DLQ）设计**：对于格式损坏或持续失败超过重试上限的毒丸消息，转入 `.dlq` Topic 防止阻塞整个分区消费进度。
