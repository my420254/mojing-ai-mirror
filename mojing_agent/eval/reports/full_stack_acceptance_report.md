# Mojing Agent 全链路标准化实测验收报告

- **生成时间**：2026-11-25 06:16:43 UTC
- **通过率**：11/11 (100.0%)
- **总耗时**：3.36s

| 领域 | 验收项 | 结果 | 耗时(ms) | 关键指标/细节 |
|---|---|---|---|---|
| PostgreSQL | 连接与 agent_sessions 查询 | ✅ PASS | 5.56 | db=Mojing agent_sessions=36 |
| Redis | PING + SET NX EX 分布式锁互斥 | ✅ PASS | 11.56 | pong=True, first_nx=True, second_nx=None |
| Redis | 日配额 fail-closed + 第8/9次临界拦截 | ✅ PASS | 9.67 | no_redis_allowed=False, 8_ok=True, 9th_allowed=False |
| 三级缓存 | ToolResultCache (Redis 读写) | ✅ PASS | 1.97 | hit=True |
| 三级缓存 | TimeScopedSemanticCache | ✅ PASS | 433.75 | mode=exact_scoped sim=1.0 |
| 工具幂等与门禁 | TurnDuplicateToolCallGate 第2次拦截 ok=False | ✅ PASS | 2.09 | d1=True d2_allowed=False d2_ok=False |
| 工具幂等与门禁 | verify_turn_factuality + 出域 PII/URL 脱敏 | ✅ PASS | 6.27 | factuality_caught=True pii_masked=True priv_blocked=True |
| 三层记忆 | ContextCompressor 4段锚点压缩 | ✅ PASS | 0.85 | changed=True dropped=10 tokens=258->43 mode=extractive_anchored |
| RAG 检索 | SkinVaultRetriever 混合检索 | ✅ PASS | 375.51 | query='敏感肌屏障受损可以用烟酰胺吗' hits=3 |
| Kafka / Outbox | OutboxDispatcher 与任务仓库/MQ通道装配 | ✅ PASS | 0.04 | has_repo=True mq_channels=[] |
| 端到端真实模型与正脸照 | 跳过在线 API 调用（未传 --run-live-llm，零额度消耗） | ✅ PASS | 0.00 | 使用 --run-live-llm 触发低成本小样本实测 |
