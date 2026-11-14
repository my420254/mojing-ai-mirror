# `internal/mq` 模块文档（Kafka 防腐层、Key 分区保序、手动提交与死信队列）

> 对应源码：[kafka.go](file:///home/yang/mojing/mojing-backend/internal/mq/kafka.go)、[metrics.go](file:///home/yang/mojing/mojing-backend/internal/mq/metrics.go)

---

## 1. 模块职责与架构图

`internal/mq` 是 `mojing-backend` 唯一的 Kafka 接入防腐层，强制替代 `kafka-go` 危险的默认行为（默认 `RoundRobin` 乱序发送、`ReadMessage` 自动提交 Offset 导致处理失败丢消息），统一封装同步有序生产（`Writer`）、手动提交消费（`Process` / `Run`）、指数退避重试及死信队列（DLQ）投递。

```mermaid
flowchart LR
    Producers["业务生产者<br/>status 超时回写等"] -->|"key=&taskID (Hash Balancer)"| MqWriter["mq.Writer<br/>同步顺序写入 Kafka"]
    KafkaCluster["Kafka 集群<br/>TLS + SASL_SSL/SCRAM"] -->|"FetchMessage (非自动提交)"| MqConsumer["mq.Consumer / Process"]
    MqConsumer -->|"回调业务处理"| BizWorker["status.Worker /<br/>dialogue.Worker"]
    BizWorker -->|"成功"| CommitOffset["CommitMessages<br/>手动提交位点"]
    BizWorker -->|"持续失败/毒丸"| SendDLQ["投递 DLQ (<topic>.dlq)<br/>再提交位点防阻塞"]
    MqConsumer --> MqMetrics["metrics.go<br/>Prometheus 消费/DLQ 指标"]
```

---

## 2. 核心流程时序图

```mermaid
sequenceDiagram
    autonumber
    participant KafkaBroker as Kafka集群
    participant MqLoop as mq.Consumer
    participant BizHandler as 业务Worker(status/dialogue)
    participant DLQWriter as DLQ生产者

    loop 消费循环 (ctx 未取消)
        MqLoop->>KafkaBroker: FetchMessage(ctx) 仅拉取不提交位点
        KafkaBroker-->>MqLoop: 返回 kafka.Message
        MqLoop->>BizHandler: Handle(ctx, msg)
        alt 处理成功
            BizHandler-->>MqLoop: return nil
            MqLoop->>KafkaBroker: CommitMessages(ctx, msg)
        else 瞬时异常且未达重试上限
            BizHandler-->>MqLoop: return err
            MqLoop->>MqLoop: 退避等待后重投业务 Handler
        else 达到最大重试或不可恢复错误
            MqLoop->>DLQWriter: 写入 <topic>.dlq（附带原始 key/value/错误头）
            MqLoop->>KafkaBroker: CommitMessages(ctx, msg) 推进位点防止阻塞分区
        end
    end
```

---

## 3. 文件与组件清单

| 文件 | 核心符号 | 核心职责 |
| :--- | :--- | :--- |
| [kafka.go](file:///home/yang/mojing/mojing-backend/internal/mq/kafka.go) | `Settings`, `security()`, `Writer`, `Consumer`, `Process`, `Run`, DLQ 逻辑 | 封装 TLS/SASL、Key 哈希分区、手动 Commit、`FetchMessage` 消费循环与 DLQ 投递 |
| [metrics.go](file:///home/yang/mojing/mojing-backend/internal/mq/metrics.go) | Prometheus Counter / Histogram | 统计消费成功/重试/DLQ 计数与单条处理耗时 |

---

## 4. 结构体 / 类与字段参数详解

### `Settings`（[kafka.go](file:///home/yang/mojing/mojing-backend/internal/mq/kafka.go#L31-L49)）

| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `Brokers` | `[]string` | Kafka Broker 地址列表 |
| `SecurityProtocol` | `string` | `PLAINTEXT` / `SASL_PLAINTEXT` / `SSL` / `SASL_SSL`（兼容大小写与横杠） |
| `SASLMechanism` | `string` | `PLAIN` / `SCRAM-SHA-256` / `SCRAM-SHA-512` |
| `SSLCALocation` / `SSLVerify` | `string` / `bool` | 自定义 PEM 根证书路径及是否校验证书链 |
| `FromEarliest` | `bool` | 消费者组无已提交位点时是从 `FirstOffset` 还是 `LastOffset` 起步 |

---

## 5. 核心函数与方法逐一剖析

1. **为什么禁止业务直调 `kafka-go` 默认 API** ([kafka.go](file:///home/yang/mojing/mojing-backend/internal/mq/kafka.go#L6-L10))
   - **生产乱序陷阱**：`kafka.Writer` 未配 `Balancer` 时默认 `RoundRobin` 轮询所有分区，直接忽略 `Message.Key`，导致同一个 `task_id` 的 `accepted` 和 `completed` 落到不同分区产生乱序。`mq.Writer` 强制使用基于 Key 哈希的分区器。
   - **消费丢消息陷阱**：`Reader.ReadMessage` 会在返回消息给业务前就标记提交，一旦业务落库报错或服务重启即永久丢消息；`mq` 强制使用 `FetchMessage` + 业务成功后显式 `CommitMessages`。
2. **`security()`** ([L54-L60+](file:///home/yang/mojing/mojing-backend/internal/mq/kafka.go#L54-L60+))
   - 自动兼容旧版配置习惯（如仅填 `UserName` 自动升级为 `SASL_PLAINTEXT`），支持 PEM CA 加载与 SCRAM 机制。

---

## 6. 设计原则与架构思路

- **防腐层（Anti-Corruption Layer）**：将第三方库容易踩坑的默认行为全部锁死在 `internal/mq` 内部，只暴露安全的 `Writer` 与手动提交 `Run`/`Process`。

---

## 7. 生产防坑指南

1. **毒丸消息（Poison Pill）阻塞分区**：若某条损坏 JSON 消息无限重试且不提交 Offset，整个分区的后续所有正常用户任务都会卡死；必须配置有限重试 + DLQ 兜底后推进 Offset。
2. **Broker 端 `CommitMessages` 顺序性**：消费单分区内同一批消息应严格顺序处理再提交位点，切忌开并发协程池乱序提交低位点覆盖高位点。

---

## 8. 高频面试八股关联

- **Kafka 如何保证消息不丢失与局部有序**：生产者 `acks=all` + 同一 `Key` 哈希进同一分区；消费者关闭自动提交，业务事务成功后手动 `Commit`。
- **At-Least-Once + 幂等 = Exactly-Once 业务语义**：消费端配合数据库唯一键（`mq_consumed_messages`）容忍重平衡导致的重复投递。
