# 06: 深度斩草除根——清理残留僵尸 Subagent 文件、LangGraph 死旁路、dream_wakeup 幽灵形参与无消费者账本 IO

Status: resolved
Type: task
Blocked by: 05

## 背景（Carbon 终审发现的 6 处未清理干净的半截子残留）

工单 `01`~`05` 虽已摘除运行时顶层入口并通过 387 项单测，但仍残留约 **5,000 行**零生产调用的死文件、幽灵参数与历史包袱，必须一次性彻底清零：

## 具体清理清单

### 1. 彻底删除零调用的僵尸 Subagent 目录与 `SubagentStore`（~3,650 行）
- 物理删除以下生产零调用目录与文件：
  - `/home/yang/mojing/mojing_agent/Mojing/subagent/skin_diary/`（整目录删除）
  - `/home/yang/mojing/mojing_agent/Mojing/subagent/deep_report/`（整目录删除，含早已在 ADR-0001 废除的 914 行本地 `pipeline.py`）
  - `/home/yang/mojing/mojing_agent/Mojing/subagent/base.py`、`catalog.py`、`definition.py`、`runner.py`、`runtime.py`、`checkpointer.py`
  - `/home/yang/mojing/mojing_agent/Mojing/storage/subagent_store.py`（1,079 行）
  - `/home/yang/mojing/mojing_agent/Mojing/storage/subagent_runtime_repo.py`（212 行）
- 同步清理引用：
  - `Mojing/subagent/__init__.py`：仅导出 `cabinet_hitl` 纯服务端表级 HITL 函数（或保持精简 `__all__`）；
  - `Mojing/api/composition/infrastructure.py`、`agents.py`、`sessions.py`、`container.py`：彻底删除 `subagent_runtime_repo`、`subagent_store`、`skin_diary_subagent`、`deep_report_subagent`、`subagents` 等空壳字段与实例化；
  - `Mojing/api/turn_runner.py`、`Mojing/api/routes/chat.py`、`Mojing/api/routes/task_actions.py`：删除 `if c.subagent_store is not None:` 等死分支。

### 2. 彻底清除 `Mojing/` 内残留的 `langgraph` 图中断死代码与旧命名
- 修改 `/home/yang/mojing/mojing_agent/Mojing/subagent/cabinet_hitl.py`：
  - 完整保留现行生产使用的 `create_cabinet_hitl_ticket`、`resolve_cabinet_hitl_action`、`is_cabinet_hitl_card_decision`、`parse_device_cabinet_hitl_decision` 等纯 PostgreSQL `backend.hitl_approvals` 原子表级函数；
  - 删除第 432~637 行已废弃的 `StateGraph` / `interrupt` / `Command` 旧函数（`build_cabinet_hitl_graph`、`request_cabinet_write_hitl`、`resume_cabinet_write_hitl`）及顶部 `langgraph` / `checkpointer` import；
  - 同步清理 `Mojing/api/routes/task_actions.py` 中调用 `request_cabinet_write_hitl` / `resume_cabinet_write_hitl` 的旧分支（统一走表级 `create_cabinet_hitl_ticket` / `resolve_cabinet_hitl_action`）。
- 将 `Mojing/agent/turn_orchestrator.py`、`Mojing/api/server.py`、`Mojing/api/composition/container.py` 中的历史遗留属性名 `_langgraph_mini_chat_model` / `_langgraph_mini_chat_models` 重命名为 `_cached_mini_chat_model` / `_cached_mini_chat_models`。
- **硬指标**：`grep -rn "langgraph" Mojing/` 输出必须完全为空！

### 3. 拔除散落在 7 个文件中的 `dream_wakeup` / `DREAM` 幽灵形参与分支
- 从以下文件中彻底移除 `dream_wakeup`、`dream_maintenance_fn`、`DREAM_MAINTENANCE_*`、`MojingTaskType.DREAM`、`MojingTaskStream.BACKGROUND` 等死参数与死分支：
  - `Mojing/api/session_ingress.py`
  - `Mojing/rag/ingest_worker.py`
  - `Mojing/memory/memory_extract.py`
  - `Mojing/runtime/executors/skin_profile_sync.py`
  - `Mojing/runtime/executors/deep_report.py`
  - `Mojing/runtime/completions/deep_research.py`
  - `Mojing/agent/background/cron_scheduler.py`（保留对数据库中可能已存 `__system__:dream_maintenance` 行静默忽略不报错的最小判断即可，删除 `ensure_dream_maintenance_cron_job` 与 `dream_maintenance_fn`）

### 4. 移除无消费者的 `memory_ledger` 空转数据库写操作
- `DreamSubagent` 下线后，`agent.agent_memory_ledgers` 已无任何下游读取消费者。
- 从 `Mojing/api/composition/infrastructure.py`、`sessions.py`、`background.py`、`container.py`、`Mojing/storage/session_store.py`、`Mojing/memory/memory_extract.py` 中移除 `memory_ledger_repo` / `memory_ledger_store` 的运行时写入调用（保留 `task_actions.py` 账号注销时的表清理 SQL 不动，不改 DB 迁移），删除无引用的 `Mojing/storage/memory_ledger_repo.py` 与 `Mojing/memory/ledger_store.py`（若 `MemorySnapshot` 数据结构仍被 `memory_extract.py` 返回值使用，仅保留轻量 dataclass 或内联至 `memory_extract.py`）。

### 5. 清理 `UnloadSkillTool` 死类、`SKIN_NOTES.md` 残余常量与 Python 3.14 弃用警告
- `Mojing/tools/builtin/skill.py` & `Mojing/tools/builtin/__init__.py`：删除未注册的死类 `UnloadSkillTool`；
- `Mojing/context/providers.py`：L137 改为 `if spec.doc_name == "USER.md":`，并将 L1696 的 `datetime.utcnow()` 替换为 `datetime.now(UTC).replace(tzinfo=None)` 消除 Python 3.14 `DeprecationWarning`；
- `Mojing/storage/document_repo.py`：移除 `"SKIN_NOTES.md"` 映射与未使用的 `MAX_SKIN_NOTES_CHARS = 800`。

## 允许同步更新/清理的旧单测白名单（对应已废除死代码）
1. `tests/agent/test_phase3_research_workers_and_direct_dispatch.py`、`tests/harness/test_harness_four_layers.py`、`tests/runtime/test_convergence_05_bypasses_and_skinvault.py`：移除针对已删除死文件 `Mojing.subagent.deep_report.pipeline` 与 `build_cabinet_hitl_graph` 的过时测试函数，保留其余有效测试断言。
2. `tests/tools/test_batch1_dedup_and_auth.py`、`tests/runtime/test_deep_report_and_cabinet_hitl.py` 及传入 `subagent_store=None` 的单测夹具：同步移除已删除模块的死 import 与多余关键字参数。

## 验收门禁
1. `grep -rn "langgraph\|UnloadSkillTool\|SKIN_NOTES\|dream_wakeup\|SubagentStore" Mojing/` 输出为空；
2. `.venv/bin/python -m compileall -q Mojing` 通过；
3. `bash script/run_arch_watchdog.sh` 新增越界违规 `= 0`；
4. `PYTHONPATH=/home/yang/mojing/mojing_agent ./.venv/bin/python -m pytest tests/ -q` 全量 100% 通过；
5. 重启 `:8003` 并通过 `:8000` 实跑真链路对话验收 + 清理测试数据，更新本工单为 `Status: resolved`。

## Comments
