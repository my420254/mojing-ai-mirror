# 共享 PostgreSQL 实例下的单点 DDL 管理与表级 Single-Writer 边界

- **Status**: Accepted

`mojing-backend`（Go）与 `mojing_agent`（Python）共享同一 PostgreSQL 实例下的 `backend.*` 与 `agent.*` 两个 schema，以保留Agent 回合前通过只读连接（`acquire_readonly`）低延迟聚合用户业务快照的能力，避免每次对话走跨进程 HTTP N+1 查询。但为消除跨语言迁移冲突与双写竞态，全库锁死两条硬边界：(1) `mojing-backend/migrations`（`mojing-migrate`）是全库唯一 DDL 演进真源；(2) 每张表必须具备单一写主权（Single-Writer），禁止同一张表或同一状态字段既由 Python Executor 旁路直写、又由 Go Kafka 消费者并发投影覆盖。
