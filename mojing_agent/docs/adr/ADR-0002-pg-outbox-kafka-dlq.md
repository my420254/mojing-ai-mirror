# ADR-0002: 重型异步任务采用 PG Transactional Outbox + 现有 Kafka + DLQ

- **Status**: Accepted (Updated by [ADR-0008](./ADR-0008-three-tier-memory-and-single-agent-convergence.md)：内部任务已收口至 PG DB-First + `InMemoryTaskQueue`，并下线 `dream` 任务)
- **Date**: 2026-11-18

## Context
测肤、深度报告、肌肤日记、护肤柜调研 4 类异步重任务需要可靠投递、防多副本重复抢占与失败死信追踪；历史上曾讨论引入 RocketMQ，并残留独立草稿表 `Mojing/runtime/kafka/skin_diary_outbox.py`。

## Decision
1. 测肤、深度报告、肌肤日记、护肤柜调研 4 类**外部重任务**统一采用 **PostgreSQL Transactional Outbox（`Mojing/runtime/outbox.py`，表 `agent.agent_runtime_tasks`）+ 现有 Kafka + `.dlq` 主题**；**不引入 RocketMQ**，避免双 MQ 运维面（Agent 内部轻后台任务 `postprocess` / `memory_extract` / `dream` 等仍走既有 Redis Stream，见 `Mojing/api/composition/background.py`）。
2. 状态终态收口方向：重任务 Executor 只返回 `TaskExecutionResult`，运行任务表状态流转统一由 `OutboxDispatcher` 更新（按单服务渐进收口，先动 `skin_diary`）；确认 `skin_diary_outbox.py` 无生产引用后再归档。

## Consequences
- 优点：利用 `FOR UPDATE SKIP LOCKED`、60s 僵尸任务回收和统一 `OUTBOX_DLQ_TOPICS` 闭环，复用已有 PG 与 Kafka 基础设施。
- 代价：过渡期 `skin_diary` / `deep_report` / `skincare_cabinet` Executor 仍存在重复调用 `mark_succeeded` / `mark_failed` 的代码待逐步收口。

## Confirmation
- 死信主题路由测试：`tests/runtime/test_outbox_dlq.py`（验证 4 类重任务达重试上限或 `retryable=False` 时写对应 `.dlq`）。
- 调度与多副本抢锁测试：`tests/infra/test_outbox_dispatcher.py`、`tests/infra/test_outbox_multi_pod_concurrency.py`。
- `skin_diary` 状态单写收口锁定：`tests/runtime/test_skin_diary_single_writer.py`、`tests/runtime/test_skin_diary_local_persist.py`。
