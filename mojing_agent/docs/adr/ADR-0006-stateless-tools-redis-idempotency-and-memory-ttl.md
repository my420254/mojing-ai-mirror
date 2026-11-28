# ADR-0006: 无状态工具注入、Redis Fail-Closed 幂等、Single-Writer Outbox 与记忆 TTL

- **Status**: Partially Superseded by [ADR-0008](./ADR-0008-three-tier-memory-and-single-agent-convergence.md)（Decision 1~5 保持有效；Decision 6 未启用的 FastMCP 扩展已下线）
- **Date**: 2026-11-19

## Context
在全仓代码与运行态审计中发现 6 类破坏多租户隔离、延迟稳定性和状态一致性的非标实现：
1. `Mojing/infra/tool_cache.py` 在 Redis 旁维护了单机进程内 `TTLCache`（`_local_cache`、`_local_write_states`），且在 Redis 不可用时 `claim_write_state` 静默退回单机内存字典，导致多 Pod 缓存分裂、写幂等锁脑裂；同时 `_node_weather` 与 `QueryWeatherTool` 未共享同一 Redis 缓存命名空间。
2. `Mojing/runtime/executors/deep_report.py`、`skincare_cabinet.py`、`skin_diary.py` 在 MQ 投递失败时吞掉异常静默退回本地同步执行，且内部直接调用 `runtime_task_repo.mark_succeeded/mark_failed`，与 `OutboxDispatcher` 双写 `agent.agent_runtime_tasks`。
3. 11 个业务工具文件（16 个工具）仍使用 `set_context()` 将 `tenant_key` / `session_key` / `device_id` 写入可变实例属性，且 `conversation_graph.py:_execute_pending_tools` 存在绕过 `ToolExecutionRuntime` 的 `else:` 裸调分支。
4. `conversation_graph.py`（`_node_weather`、`_node_hard`）与 `router.py` 在每回合内部重复构造 `VolcengineChatModel`，反复重建 HTTP 连接池；`_node_hard` 内联散落 `if/else` 强规则提示词。
5. `USER.md` 长期画像缺少易变事实 `expires_at` TTL 过滤与实时 GPS 冲突屏蔽，且 `_UpdateUserSectionTool` 未拦截原始经纬度坐标写入。
6. `mojing_external_sources_mcp` 尚未覆盖只读产品成分检索边界。

## Decision
1. **纯 Redis 缓存与写幂等 Fail-Closed（Task 1）**：
   - 彻底移除 `ToolResultCache` 中的进程内 `TTLCache`（`_local_cache`、`_local_write_states`）及所有单机内存降级分支；无 Redis 或 Redis 异常时 `claim_write_state` 严格 fail-closed 返回 `(False, {"status": "error", "error": "idempotency_ledger_unavailable"})`。
   - `_node_weather` 统一读写 `ToolResultCache("query_weather", {"location": ..., "time_scope": ...})`。
2. **重任务 Outbox Single-Writer 收口（Task 2）**：
   - `deep_report`、`skincare_cabinet`、`skin_diary` Executor 禁止在 MQ 失败时静默退回本地同步生成，统一返回 `TaskExecutionResult.failed("mq_submit_failed", details={"retryable": True, "error_code": "MQ_SUBMIT_FAILED"})` 交由 `OutboxDispatcher` 退避重试或入 `.dlq`。
   - Executor 禁止直接调用 `runtime_task_repo.mark_succeeded/mark_failed`（`skin_profile_sync.py` 对上游父任务 `source_task_id` 的联动终态更新除外），统一通过 `TaskExecutionResult.details` 交由 `OutboxDispatcher` 单点落库。
3. **全量业务工具无状态化与运行时统一收敛（Task 3）**：
   - 全部 16 个业务工具迁至 LangChain/LangGraph `Annotated[..., InjectedToolArg]`，上下文参数对模型 OpenAI Schema 完全隐藏，`ToolExecutionRuntime` 负责剥离模型伪造字段并从 `runtime_context` 强注入。
   - 删除 `_node_hard` 的 `set_context()` 轮询以及 `_execute_pending_tools`、`session_loop.py`、`simple_action.py` 绕过 `ToolExecutionRuntime` 的裸调分支。
4. **容器级 LLM 连接池复用与规则归位（Task 4）**：
   - 在 `conversation_graph.py` 新增 `_resolve_mini_chat_model(c, ...)` 容器级单例缓存，`router.py` 复用缓存/注入的 `mini_llm`，消除每回合重建 `VolcengineChatModel` 连接池开销。
   - 将 `_node_hard` 内联强规则提示词收口到 `Mojing/harness/tool_gates.py::build_turn_guardrail_messages`。
5. **`USER.md` TTL 过滤与坐标写入拦截（Task 5）**：
   - 在 `Mojing/context/providers.py` 实现 `filter_expired_user_memory`，读取 `USER.md` 时自动剔除过期 `[expires_at=...]` 行、原始 GPS 坐标行，并在当次请求携带实时 `authorized_location` 时自动屏蔽历史城市行。
   - 在 `Mojing/agent/background/postprocess.py::_UpdateUserSectionTool.execute` 拦截原始经纬度坐标写入。
6. **FastMCP 外部只读边界扩展（Task 6）**：
   - 在 `Mojing/mcp/external_sources_server.py` 新增只读 `mojing_product_ingredient_lookup` 工具（`readOnlyHint=True`, `idempotentHint=True`, `destructiveHint=False`），严格限定查询 `product_monograph` 类别并在缺库/异常时 fail-closed。

## Consequences
- **优点**：消除跨租户实例状态污染与单机假幂等锁；重任务状态与重试/DLQ 严格单一写入；消除每回合重建 HTTP 客户端延迟；`USER.md` 不会再以过期状态或旧城市污染实时定位对话。
- **代价**：写幂等工具在 Redis 不可用时将显式拒绝写入（符合 fail-closed 生产原则）；历史测试中直接调用 `tool.set_context()` 或依赖 MQ 失败静默降级的用例需按新契约传入 `runtime_context` / 使用 `OutboxDispatcher`。

## Confirmation
- `tests/infra/test_tool_cache_redis_strict.py`
- `tests/runtime/test_executor_single_writer.py`
- `tests/tools/test_all_tools_stateless_injected_args.py`
- `tests/agent/test_model_pool_and_clean_graph.py`
- `tests/agent/test_user_memory_volatile_ttl.py`
- `tests/mcp/test_external_sources_mcp.py`
- 全量回归：`./.venv/bin/python -m pytest tests/ -q`（147 passed）与 32 题黄金路由评测（100.0% accuracy, 36.41 µs avg）。
