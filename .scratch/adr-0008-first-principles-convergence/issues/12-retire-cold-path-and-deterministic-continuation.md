# Issue 12: 下线每轮后台 `ColdPathHook` LLM 猜谜，异步任务串联归位为确定性工具参数 (`after_complete`)

Status: resolved
Depends-On: issues/11-full-regression-product-e2e-and-final-audit.md
Spec: `/home/yang/mojing/.scratch/adr-0008-first-principles-convergence/spec.md`

## 一、背景与第一性原理问题

当前对话链路存在严重的“诱导承诺 + 后台反向脑补”自激闭环：
1. `Mojing/tools/image_tools.py` 的 `AnalyzeImageTool._submitted_message_focus()` 硬编码了 `"肤况分析成功并同步后会自动生成今日护肤建议/肌肤日记"`，导致用户只发正脸照一句话不说（`message=""`）时，主模型被诱导承诺会自动生成肌肤日记；
2. 每轮对话结束后，`turn_runner.py` 都会通过 `post_turn.py` 无条件派发 `obligation_extract` 任务调用 `ColdPathHook`（`hook_llm`），既浪费每轮 1 次后台 LLM 调用，又根据助手自己的回复反向脑补出 `generate_skin_diary` 待办写入 `agent.agent_obligations`，等测肤完成后自动乱触发肌肤日记。

**第一性原理决策**：异步任务完成后的后续动作属于**确定性工作流回调（Continuation）**，绝不是自然语言记忆抽取。由前台工具显式可选参数 `after_complete` 在任务提交时 100% 确定性写入 `agent.agent_obligations`；彻底物理删除 `ColdPathHook` 整条每轮 LLM 猜谜链路。

## 二、精确改造清单

### 1. `Mojing/tools/image_tools.py`（确定性回调参数 + 清除诱导话术）
- 在 `AnalyzeImageArgs` 新增唯一模型可见可选参数（其余 `InjectedToolArg` 保持不变）：
  ```python
  after_complete: Literal["none", "skin_diary", "deep_report"] = Field(
      default="none",
      description=(
          "Optional deterministic continuation after skin image analysis succeeds. "
          "MUST stay 'none' unless the user EXPLICITLY asked in the current turn to generate "
          "today's skin diary ('skin_diary') or a deep skin report ('deep_report') right after photo analysis. "
          "When the user only uploads a photo or asks to check skin status, MUST be 'none'."
      ),
  )
  ```
- `AnalyzeImageTool.__init__` 新增可选依赖 `obligation_repo: Any | None = None`（保存为 `self._obligation_repo`）。
- `prepare_task(..., after_complete: str = "none", ...)`：规范化 `clean_after = str(after_complete or "none").strip().lower()`（非法值回退为 `"none"`），并传入 `build_image_analysis_envelope(..., after_complete=clean_after)` 写入 `payload["after_complete"]`。
- `on_task_submitted(self, task: TaskEnvelope, queue_id: str)`：
  - 当 `after_complete == "none"` 或 `self._obligation_repo is None` 时，**绝不创建任何 obligation**！
  - 当 `after_complete in {"skin_diary", "deep_report"}` 且 `self._obligation_repo is not None` 时，确定性写入 `agent.agent_obligations`：
    - `action_type = "generate_skin_diary"`（若 `"skin_diary"`）或 `"generate_deep_report"`（若 `"deep_report"`）
    - `dependency_type = "image_analysis_succeeded"`
    - `origin_session = str(task.payload.get("origin_session_key") or task.session_key or "")`
    - `payload`: 包含 `"source": "tool_explicit"`、`"origin_session_key": origin_session`、`"dependency_ref_type": "runtime_task"`、`"dependency_ref_id": task.task_id`、`"dependency_business_ref_type": "image_analysis_job"`、`"dependency_business_ref_id": str(task.payload.get("job_id") or "")`；若为 `skin_diary`，附带 `"generation_input": {"source": "mixed", "evidence": str(task.payload.get("query") or "用户明确要求测肤完成后生成今日肌肤日记"), "regeneration_reason": "user_requested_after_image_analysis"}`；若为 `deep_report`，附带 `"user_query": str(task.payload.get("query") or "用户明确要求测肤完成后生成深度分析报告")`。
    - `evidence`: `{"user_message": str(task.payload.get("query") or ""), "dependency_ref_id": task.task_id, "dependency_ref_type": "runtime_task"}`
    - `dedupe_key = f"explicit:{task.tenant_key}:{task.task_id}:{action_type}"`
    - 调用 `await self._obligation_repo.create_pending(...)`。
- **修复 `_submitted_message_focus` 与 `durable_result`**：
  - 按 `task.payload.get("after_complete", "none")` 严格返回客观事实：
    - `"none"`：`"已提交这张照片的肤况检测任务，检测结果出来后会同步给你。"`（**严禁出现“会自动生成肌肤日记/护肤建议/深度报告”字样！**）
    - `"skin_diary"`：`"已提交这张照片的肤况检测任务，检测完成后会自动为你生成今日肌肤日记。"`
    - `"deep_report"`：`"已提交这张照片的肤况检测任务，检测完成后会自动为你生成深度分析报告。"`
  - `model_guidance` 收敛为：`"图片检测任务已提交后台队列，尚未完成。请如实告知检测已开始处理；仅当 after_complete 不为 none 时才可说明后续会自动生成对应产物，本轮严禁再调用 check_runtime_status、deep_research 或 generate_skin_diary。"`

### 2. `Mojing/tools/deep_research.py` 与 `Mojing/tools/skincare_cabinet.py` 确定性回调绑定
- `Mojing/tools/deep_research.py`：
  - `DeepResearchArgs` 新增可选参数：
    ```python
    after_complete: Literal["none", "skin_diary"] = Field(
        default="none",
        description=(
            "Optional deterministic continuation after deep skin report succeeds. "
            "MUST stay 'none' unless the user EXPLICITLY asked to generate today's skin diary "
            "after the deep report finishes."
        ),
    )
    ```
  - `DeepResearchTool.__init__` 新增可选 `obligation_repo: Any | None = None`。
  - `prepare_task` 将 `after_complete` 写入 `payload["after_complete"]`；`on_task_submitted` 在 `after_complete == "skin_diary"` 且 `self._obligation_repo is not None` 时确定性调用 `create_pending`（`action_type="generate_skin_diary"`, `dependency_type="deep_report_succeeded"`, `payload={"source": "tool_explicit", "origin_session_key": ..., "dependency_ref_type": "runtime_task", "dependency_ref_id": task.task_id, "generation_input": {"source": "mixed", "evidence": ..., "regeneration_reason": "user_requested_after_deep_report"}}`, `dedupe_key=f"explicit:{task.tenant_key}:{task.task_id}:generate_skin_diary"`）。
- `Mojing/tools/skincare_cabinet.py` & `Mojing/runtime/completions/skincare_cabinet.py`：
  - **严禁修改 `MutateSkincareCabinetArgs` 的模型可见 JSON Schema**！
  - `MutateSkincareCabinetTool.__init__` 新增可选 `obligation_repo: Any | None = None`；在 `action == "research_and_add"` 提交 `prepared` 任务后，若 `self._obligation_repo is not None`，确定性调用 `create_pending`（`action_type="confirm_skincare_cabinet_record"`, `dependency_type="cabinet_product_research_succeeded"`, `payload={"source": "tool_explicit", "origin_session_key": ..., "dependency_ref_type": "runtime_task", "dependency_ref_id": prepared.task_id}`, `dedupe_key=f"explicit:{tenant_key}:{prepared.task_id}:confirm_skincare_cabinet_record"`）。
  - 在 `SkincareCabinetCompletionCoordinator.handle_completed`（`Mojing/runtime/completions/skincare_cabinet.py`）中：若 `product` 已 `int(product.get("in_cabinet") or 0) == 1`（例如本地 HTTP 直连模式已直接落柜），先将待办取消或标记已消费而不重复派发 `cabinet_product_record` 任务；仅当 `in_cabinet == 0`（如外部 MQ 仅完成调研未入柜）时才调用 `_dispatch_obligations` 自动落柜。
- `Mojing/api/composition/agents.py`：
  - 给 `AnalyzeImageTool(...)`、`MutateSkincareCabinetTool(...)`、`DeepResearchTool(...)` 均注入 `obligation_repo=infra.obligation_repo`。

### 3. 彻底物理删除 `ColdPathHook` 每轮猜谜链路与全部悬空死文件
- **物理删除以下 6 个文件**：
  1. `Mojing/agent/background/cold_path.py`
  2. `Mojing/workspace/cold_path.md`
  3. `Mojing/runtime/executors/obligations.py`
  4. `Mojing/runtime/post_turn.py`
  5. `Mojing/runtime/turn_facts.py`
  6. `Mojing/harness/hooks.py`
- **清理关联引用（确保零残留、AST `dead=0`）**：
  - `Mojing/runtime/side_effects.py`：移除顶部未使用的 `from Mojing.harness.hooks import TurnContext`、`SubmittedTask`、`PostTurnEffects`，仅保留 `StagedSideEffect` 与 `SideEffectBuffer`。
  - `Mojing/api/turn_runner.py`：移除 `enqueue_post_turn_tasks` 与 `collect_turn_facts` 的导入及第 1001-1020 行的调用块。
  - `Mojing/api/composition/background.py`：移除 `ColdPathHook`、`make_obligation_extract_executor`、`obligation_extract_executors` 及 `WorkerSpec("worker-obligation-extract", ...)`。
  - `Mojing/runtime/executors/__init__.py`：移除 `make_obligation_extract_executor` 导入与 `__all__` 项。
  - `Mojing/runtime/streams.py` & `Mojing/runtime/task_types.py` & `Mojing/tools/runtime_status.py`：移除 `OBLIGATION_EXTRACT = "obligation_extract"` 及 `"obligation_extract"` 字符串。
  - `Mojing/workspace/TOOL.md`（第 9 行）与 `Mojing/skills/deep_report_scene/SKILL.md`（第 23 行）：将文案中“由后台 `ColdPath` 待办履约”更新为“调用 `analyze_image(after_complete='skin_diary' | 'deep_report')` 或 `deep_research(after_complete='skin_diary')` 显式声明后续动作；用户未明确要求时保持默认 `'none'`”。

### 4. 白名单测试更新（严禁触碰白名单外断言）
- `tests/runtime/test_deep_report_and_cabinet_hitl.py`：将 `test_cold_path_and_deep_report_completion_fulfills_skin_diary_obligation` 更新为验证 `AnalyzeImageTool`（`after_complete="none"` 绝不建待办、`after_complete="skin_diary"` 建待办）与 `DeepResearchTool(after_complete="skin_diary")` + `DeepResearchCompletionCoordinator` 确定性履约派发肌肤日记。
- `tests/runtime/test_first_principles_convergence.py`：移除 `ColdPathHook` / `TurnContext` 导入与旧 `test_cold_path_recognizes_mutate_skincare_cabinet_confirm_and_research`，新增对 `AnalyzeImageTool` 默认 `"none"` 零待办及不含“自动生成肌肤日记”话术的直接断言。
- `tests/infra/test_outbox_dispatcher.py`、`tests/runtime/test_redis_stream_retirement_and_remember.py`：将内部内存队列示例任务类型从 `obligation_extract` 替换为存活的 `memory_extract`（`MojingTaskType.MEMORY_EXTRACT` / `MojingTaskStream.MEMORY_EXTRACT`）。

## 三、验收标准

1. `grep -rn "ColdPathHook\|cold_path\|obligation_extract\|OBLIGATION_EXTRACT\|PostrunHook\|enqueue_post_turn_tasks\|collect_turn_facts" Mojing/` 输出为空。
2. 常驻 6 核心工具、`remember`、`mutate_skincare_cabinet` 的模型可见 JSON Schema 100% 不变。
3. 运行 `pytest tests/runtime/test_deep_report_and_cabinet_hitl.py tests/runtime/test_first_principles_convergence.py tests/infra/test_outbox_dispatcher.py tests/runtime/test_redis_stream_retirement_and_remember.py -q` 全部通过。
