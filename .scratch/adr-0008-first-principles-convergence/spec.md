# Spec: Mojing Agent 第一性原理彻底收口（唯一三层记忆 + SkinVault 唯一鉴品源 + 零死码 + 唯一评测入口）

Status: ready-for-agent
ADR: `/home/yang/mojing/mojing_agent/docs/adr/ADR-0008-three-tier-memory-and-single-agent-convergence.md`

## 一、不可妥协的硬要求（Non-Negotiables）

1. **只读保护红线**：
   - `mojing_agent/eval/golden/*.py` 所有冻结黄金集与盲测集 100% 只读（`git diff eval/golden/` 必须为空）。
   - `mojing_agent/eval/reports/` 既有基线报告严禁覆盖或删除。
   - `mojing-backend/migrations/` 所有已合并 SQL 迁移文件 100% 只读，运行时严禁执行任何 `CREATE/DROP/ALTER TABLE` DDL。
   - **依赖边界（已获用户显式授权精简）**：严禁新增任何第三方依赖（`Pillow` 已在 `.venv` 中，补充声明至 `requirements.txt` 即可）；**允许且要求**从 `requirements.txt` 移除已零引用的 8 个僵尸依赖：`langgraph`、`langgraph-checkpoint-postgres`、`psycopg[binary]`、`psycopg-pool`、`fastmcp`、`openpyxl`、`tos`、`rank-bm25`。
2. **Prefix Cache 指纹底线**：
   - 主 Agent 常驻 6 个核心工具（`retrieve_evidence`、`search_skincare_knowledge`、`load_skill`、`list_skincare_cabinet`、`query_weather`、`check_runtime_status`）的名称与 OpenAI JSON Schema 保持 100% 不变。
   - 按需延迟工具 `remember`（`RememberArgs`）与 `mutate_skincare_cabinet` 的模型可见 JSON Schema 亦保持不变（内部通过构造函数或 `InjectedToolArg` 注入依赖）；**已获用户显式确认**：允许给按需延迟工具 `analyze_image` 新增默认可选参数 `after_complete: Literal["none", "skin_diary", "deep_report"] = "none"`，给 `deep_research` 新增默认可选参数 `after_complete: Literal["none", "skin_diary"] = "none"`，替代旧 `ColdPathHook` LLM 猜谜。
   - 稳定系统前缀 `STABLE` 统一加载 `SOUL.md`、`Agent.md`、`TOOL.md`、`compliance.md`（小程序/硬件端面分离），`USER.md` 注入 `WARM` 个人温热槽并打通 `chat` / `standard` / `hard` 全车道，不常驻注入 `SKIN_NOTES.md` 或动态时间戳。
3. **测试更新白名单（已获用户显式确认按新唯一架构更新/移除死模块测试，其余存量业务断言严禁弱化）**：
   - Phase 1（`01`~`06` 已完成）：已清理 `tests/mcp/test_external_sources_mcp.py`、`tests/runtime/test_daily_dream_cron_and_policy.py` 等旧测试。
   - Phase 2（`07`~`11` 已完成）：已完成商品鉴定、`RememberTool` 同步写 `USER.md`、零死模块与评测入口收敛。
   - Phase 3（`12`~`15` 本批次允许更新/清理的白名单，交付时单列测试 diff 说明）：
     1. `tests/runtime/test_deep_report_and_cabinet_hitl.py`：移除对已退役 `Mojing.agent.background.cold_path.ColdPathHook` 与 `Mojing.harness.hooks.TurnContext` 的测试，替换为验证 `AnalyzeImageTool(after_complete="none" | "skin_diary" | "deep_report")` 与 `DeepResearchTool(after_complete="none" | "skin_diary")` 确定性写入/不写入 `agent.agent_obligations` 并由 `DeepResearchCompletionCoordinator` / `skin_profile_sync` 履约派发。
     2. `tests/runtime/test_first_principles_convergence.py`：移除顶部 `Mojing.agent.background.cold_path` / `TurnContext` 导入及 `test_cold_path_recognizes_mutate_skincare_cabinet_confirm_and_research`，替换为验证“纯发图 `after_complete='none'` 零待办 + 显式传参才建待办 + `mutate_skincare_cabinet(action='research_and_add')` 确定性入柜绑定”。
     3. `tests/infra/test_outbox_dispatcher.py`、`tests/runtime/test_redis_stream_retirement_and_remember.py`：将验证进程内 `InMemoryTaskQueue` 路由所用的示例枚举从已下线的 `obligation_extract` / `MojingTaskStream.OBLIGATION_EXTRACT` 切换为存活的 `memory_extract` / `MojingTaskStream.MEMORY_EXTRACT`（或 `skin_profile_sync`），完整保留队列与 Outbox 双轨隔离断言。

## 二、本次不做的范围（Out of Scope）

- 不删除或修改 PostgreSQL 中已存在的物理表结构（不做 `DROP TABLE` / `ALTER TABLE`，`agent.agent_obligations` 表继续作为确定性任务串联回调存储表使用）。
- 不修改小程序前端（`MagicMirrorFrontEndV2`）代码；不修改 Go 网关（`mojing-backend`）公开 HTTP/SSE 路由契约（保留 `Mojing/api/routes/cabinet.py` 中仍被 Go `handler.go` 调用的 `/internal/cabinet/barcode` 以及返回 `410` 的退役守卫路由 `/internal/cabinet/recognize`、`/internal/deep-report/regenerate`）。

## 三、工单拆解与执行顺序

### Phase 1（已完成 `resolved`）
1. `issues/01-three-tier-memory-retire-dream.md` (`resolved`)
2. `issues/02-retire-zombie-subagents.md` (`resolved`)
3. `issues/03-streamline-skills-retire-unload.md` (`resolved`)
4. `issues/04-retire-unused-mcp-wrappers.md` (`resolved`)
5. `issues/05-full-regression-and-live-e2e.md` (`resolved`)
6. `issues/06-deep-purge-zombie-files-and-langgraph-residue.md` (`resolved`)

### Phase 2（已完成 `resolved`）
7. `issues/07-fix-product-recognition-and-skinvault-ssot.md` (`resolved`)
8. `issues/08-retire-postprocess-hook-unify-user-md-writer.md` (`resolved`)
9. `issues/09-purge-dead-modules-unify-completions-and-tokenizer.md` (`resolved`)
10. `issues/10-converge-eval-single-entrypoint-and-decouple-judge.md` (`resolved`)
11. `issues/11-full-regression-product-e2e-and-final-audit.md` (`resolved`)

### Phase 3（待认领执行：`12` -> `15`）
按编号顺序逐单 Claim (`Status: claimed`) -> 红绿 TDD 实现 -> 验证通过后标 `Status: resolved`：
12. `issues/12-retire-cold-path-and-deterministic-continuation.md`：彻底下线每轮后台 `ColdPathHook` LLM 猜谜（删除 `cold_path.py`、`cold_path.md`、`executors/obligations.py`、`post_turn.py`、`turn_facts.py`、`harness/hooks.py` 与 `obligation_extract` 工人），改为工具显式参数 `after_complete` 确定性回调，根治纯发图乱承诺与自动触发肌肤日记/深度报告
13. `issues/13-fix-memory-extract-chat-lane-and-telemetry-bugs.md`：修复 `memory_extract.py` 的 `MemorySnapshot(metadata=...)` 滑窗归档崩溃与 `turn_runner.py` 的 `judge_sampling_reason` 遥测异常，打通 `chat` 闲聊车道复用唯一 `SOUL.md` + `USER.md` 记忆
14. `issues/14-purge-hardcoded-tool-and-context-prompt-pollution.md`：全面清洗 `Mojing/tools/*.py` 与 `Mojing/context/providers.py` 中的僵尸话术（`notify_skin_diary_chat`、`肌肤日记助手`）与越界长篇指令剧本，确保行为规范唯一归口 `Mojing/workspace/*.md`
15. `issues/15-phase3-regression-and-silent-photo-live-e2e.md`：AST 零死模块核验、零僵尸话术扫描、`compileall`、`arch_watchdog`、全量 `pytest`、`eval --mode smoke` 及 `:8003` 重启后「纯发自拍不说话零误触 vs 显式要求测完生辰日记确定性履约」真链路验收与测试脏数据清零
