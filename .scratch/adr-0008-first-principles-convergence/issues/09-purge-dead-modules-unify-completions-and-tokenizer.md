# Ticket 09: 清理零调用死模块、统一异步 CompletionCoordinator 与唯一中文分词器、精简僵尸依赖

Status: resolved
Spec: `/home/yang/mojing/.scratch/adr-0008-first-principles-convergence/spec.md`
ADR: `/home/yang/mojing/mojing_agent/docs/adr/ADR-0008-three-tier-memory-and-single-agent-convergence.md`

## 一、背景与清理目标

经 AST 符号级可达性核查，仓内仍存在单复数重名死包 `Mojing/runtime/completion/`、零调用缓存/合并模块、空转 DB 仓储 `LLMCacheRepository`、三套重复分词/BM25 实现、HTTP/Kafka 双套完成态后处理以及 `requirements.txt` 中的 8 个零引用第三方依赖。本单一次性实现“模块唯一、分词唯一、完成协调器唯一、依赖极简”。

## 二、具体改造清单

1. **删除零调用死包与死文件（共 12 个文件）**：
   - 删除单数死包整目录 `Mojing/runtime/completion/`（含 `__init__.py`、`attention.py`、`event.py`、`policy.py`、`router.py`、`store.py`）及 `Mojing/storage/completion_event_repo.py`（所有原本 `from Mojing.storage.completion_event_repo import CompletionEventRepository` 的类型注解统一改为直接从 `Mojing.storage.postgres_completion_event_repo` 导入 `PostgresCompletionEventRepository`，并清理 `Mojing/runtime/__init__.py` 对 `Mojing.runtime.completion` 的死导出）。
   - 删除零调用模块：`Mojing/infra/semantic_cache.py`、`Mojing/runtime/memory_coalescer.py`、`Mojing/memory/session.py`（并清理 `Mojing/memory/__init__.py` 的 `SessionMemory` 导出）。
   - 删除零消费者空转仓储：`Mojing/storage/llm_cache_repo.py`，并清理 `infrastructure.py`、`container.py`、`background.py`、`cold_path.py` 中的 `llm_cache_repo` / `cache_repo` 死字段与形参。
2. **清理半截死函数、死枚举与死数据结构**：
   - `Mojing/api/routes/deep_report.py`：保留 `POST /internal/deep-report/regenerate` 返回 `410 Gone` 的退役契约路由，删除文件上方无人调用的 `_regenerate_guard` 及 `_DAILY_REPORT_CAP` / `_QUOTA_MSG` / `_SELFIE_MSG` / `_QUERY_MSG` / `_PERSIST_MSG` 死代码。
   - `Mojing/memory/ledger.py` 与 `Mojing/memory/__init__.py`：删除 0 引用的 `MemoryLedgerStatus`、`MemoryLedgerDreamStatus`、`MemoryLedgerTrigger`、`make_memory_ledger_id`、`MemoryLedgerRecord`（仅保留被 `memory_extract.py` 使用的 `MemorySnapshot` 与 `now_ms`；同步检查 `tests/tools/test_batch1_dedup_and_auth.py` 保持通过）。
   - `Mojing/runtime/executors/obligations.py`、`Mojing/runtime/executors/__init__.py`、`Mojing/api/composition/background.py`、`Mojing/runtime/task_types.py`、`Mojing/runtime/internal_recovery.py`、`Mojing/tools/runtime_status.py`、`Mojing/agent/background/cold_path.py`、`Mojing/context/runtime_tasks/skin_diary.py`、`Mojing/harness/readiness/deep_report.py`：移除 0 生产者的 `make_structured_memory_executor`、`MojingTaskType.STRUCTURED_MEMORY` 与 `MojingTaskType.SUBAGENT_DISPATCH`（`InternalTaskRecoveryService` 的历史排除集合保留字符串字面量 `{"dream", "subagent_dispatch", "postprocess", "structured_memory"}` 防止旧库孤儿行误恢复）。
3. **统一全仓唯一中文分词与轻量 BM25（移除 `Mojing/product_resolver/` 与 `rank-bm25`）**：
   - 在 `Mojing/rag/zh_tokenizer.py` 提供统一的轻量内存态 `rank_bm25_texts(query: str, corpus: Sequence[str], *, k1: float = 1.5, b: float = 0.75) -> list[float]`（内部直接复用 `zh_tokenizer` 的护肤专有词典切词逻辑，保证“壬二酸”“神经酰胺”“视黄醇”等成分词在全仓切分 100% 一致）。
   - 将 `Mojing/evidence/retrievers.py` 与 `Mojing/storage/memory_repo.py` 中对 `Mojing.product_resolver` 的调用统一迁移至 `Mojing.rag.zh_tokenizer`，随后删除 `Mojing/product_resolver/` 整个目录。
4. **解耦传输层与完成态：HTTP 直连执行器复用唯一 `CompletionCoordinator`**：
   - 检查 `Mojing/runtime/executors/deep_report.py` 与 `Mojing/runtime/completions/deep_research.py`（以及 `executors/skin_diary.py` 与 `completions/skin_diary.py`）：将重复编写的「产物落库后切块写入 `PersonalRagStore` + 触发 `dispatch_obligations_for_dependency` + 投递完成 `activation_service` 唤醒」提取并收敛到 `Mojing/runtime/completions/` 对应协调器的公共完成方法中，由 HTTP 直连分支与 Kafka 状态回调分支共同调用，杜绝两套后处理代码漂移。
5. **精简 `requirements.txt` 与同步 `script/arch_watchdog.py`**：
   - 从 `requirements.txt` 移除已确认 0 引用的 8 个依赖：`langgraph`、`langgraph-checkpoint-postgres`、`psycopg[binary]`、`psycopg-pool`、`fastmcp`、`openpyxl`、`tos`、`rank-bm25`（保留 `Pillow>=10.0.0`）。
   - 从 `script/arch_watchdog.py` 的历史存量豁免列表中移除已物理删除的文件条目（如 `llm_cache_repo.py`），确保看门狗棘轮只减不增。
   - 按 `spec.md` 白名单同步更新 `test_completion_query_failure.py`、`test_turn_factuality_and_hard_cache.py`、`test_memory_concurrency_and_cpu_decoupling.py`、`test_convergence_10_db_pruning_and_redis.py`、`test_bm25_and_long_text_hint.py`，并将 `tests/agent/test_langgraph_orchestration.py` 重命名为 `tests/agent/test_turn_orchestrator.py`。

## 三、验收标准

1. `grep -rn --exclude-dir=__pycache__ "semantic_cache\|MemoryCoalescer\|LLMCacheRepository\|product_resolver\|rank_bm25\|RuntimeCompletionRouter" Mojing/` 输出为空。
2. `bash script/run_arch_watchdog.sh` 通过（`新增越界违规=0`）。
3. `.venv/bin/python -m pytest tests/ -q` 全绿，更新本工单顶部 `Status: resolved`。
