# ADR-0002: Kafka 手动提交偏移、表级幂等与硬件对话归属闸门

- **状态**: 已采纳
- **背景**: 异步任务状态投影（`internal/status`）与硬件语音实时同步（`internal/dialogue`）涉及乱序重放、设备解绑转绑串户以及毒丸消息阻塞。
- **决策**:
  1. **手动 Commit + 重建 Reader / DLQ**: `internal/mq.Consumer` 仅在 `Handle` 成功或成功写入 `.dlq` 后显式 `CommitMessages`；DLQ 写入失败时关闭并重建 Reader 从同一 offset 重读，严禁跳过失败偏移。
  2. **单调状态机与事务锁序**: `internal/status.Store` 在单一数据库事务中按固定锁序 `mq_consumed_messages (INSERT ON CONFLICT)` -> `backend_tasks (SELECT ... FOR UPDATE)` -> `notifications` 推进状态；`decide.go` 强制终态不可逆及 `Sequence` 严格递增；缺失 `result_id` / `content_id` 的伪完成事件强制降级为 `failed (RESULT_REF_MISSING)`。
  3. **设备主会话二次归属核验**: `internal/dialogue` 对硬件消息按实时 Postgres 活跃绑定校验 `owner_user_id` 与 `binding_id`，解绑或转绑后的延迟消息记日志后提交丢弃，防止跨用户对话串户泄漏。
