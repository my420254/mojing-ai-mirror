# 01: 收口标准三层记忆并彻底下线 DreamSubagent 后台双抽税链路

Status: resolved
Type: task
Blocked by: none

## 目标

落实 `ADR-0008` Decision 1：消除五头存储与 `memory_extract` + `DreamSubagent` 双重后台 LLM 抽税及 400 报错，守住稳定前缀 Prefix Cache。

## 具体改动清单

1. **L1 稳定前缀瘦身（停注 `SKIN_NOTES.md`）**：
   - 修改 `/home/yang/mojing/mojing_agent/Mojing/context/providers.py` 中的 `main_agent_document_specs()`：仅保留 `USER.md` 与 `SOUL.md`，移除 `DocumentContextSpec("SKIN_NOTES.md", _plain_document)`。
2. **L2 滑窗预算常量对齐**：
   - 修改 `/home/yang/mojing/mojing_agent/Mojing/context/assembler.py` 中的 `ContextBudgetPolicy.max_history_tokens` 默认值，从 `6000` 对齐为 `2200`（与 `Mojing/api/composition/sessions.py` 一致）。
3. **下线 `DreamSubagent` / `DreamWakeupService` 运行链路与物理死代码**：
   - 修改 `/home/yang/mojing/mojing_agent/Mojing/api/composition/sessions.py`、`background.py`、`container.py`、`infrastructure.py` 及 `/home/yang/mojing/mojing_agent/Mojing/rag/ingest_worker.py`、`/home/yang/mojing/mojing_agent/Mojing/memory/memory_extract.py`：移除所有 `DreamScheduler`、`DreamWakeupService`、`MojingDreamSubagentRunner`、每日 dream cron 注册与 `dream_wakeup` 回调。
   - 修改 `/home/yang/mojing/mojing_agent/Mojing/runtime/internal_recovery.py`：在 `EXCLUDED_TASK_TYPES`（排除集合）中加入 `"dream"`，防止服务启动恢复时捞起数据库中历史残留的孤儿 `dream` 行。
   - 删除已无运行时引用的目录：`/home/yang/mojing/mojing_agent/Mojing/dream/`、`/home/yang/mojing/mojing_agent/Mojing/runtime/dream/`、`/home/yang/mojing/mojing_agent/Mojing/subagent/dream/`，并清理 `Mojing/subagent/__init__.py`、`Mojing/runtime/__init__.py` 中的对应导出。
4. **L3 状态记忆冲突覆盖核验**：
   - 核实 `MemoryKeeper`（`Mojing/memory/keeper.py`）与 `AgentMemory.retrieve()`（`Mojing/storage/memory_repo.py`）默认活跃检索严格过滤 `state = 'active'`（已 `supersede` 标为 `outdated` 的冲突旧条目绝不混入活跃召回）。

## TDD 与测试验收

1. 删除已废除模块的专属测试 `tests/runtime/test_daily_dream_cron_and_policy.py`。
2. 按 `spec.md` 白名单更新 `tests/runtime/test_convergence_09_ontology_and_wiki.py`、`tests/runtime/test_redis_stream_retirement_and_remember.py`、`tests/runtime/test_deep_report_and_cabinet_hitl.py`、`tests/tools/test_batch1_dedup_and_auth.py`。
3. 新增或补充三层记忆契约单测：验证 ① `main_agent_document_specs()` 不含 `SKIN_NOTES.md`；② `MemoryKeeper.store_fact()` 更新同一 topic 或 `conflict_topics` 后，`retrieve()` 只返回新 `active` 条目、不返回 `outdated` 旧条目；③ `InternalTaskRecoveryService` 明确跳过 `dream` 任务。
4. 运行：`PYTHONPATH=/home/yang/mojing/mojing_agent ./.venv/bin/python -m pytest tests/memory/ tests/context/ tests/runtime/test_convergence_09_ontology_and_wiki.py tests/runtime/test_redis_stream_retirement_and_remember.py -q` 全绿。

## Comments
