# Ticket 04: 一键沙箱 Trace 重放（Replay）与零副作用影子流量对比器（Shadow Runner）

Status: resolved
Depends-On: issues/03-binary-cot-judge-calibration-and-offline-flywheel.md
Spec: `/home/yang/mojing/.scratch/adr-0009-agentops-closed-loop/spec.md`

## 一、目标与边界

实现上线中灰度验证（Shadow Mode）与线上故障复现（Sandbox Replay）的核心基础设施 `eval/replay_and_shadow.py`：
1. **物理屏蔽一切写副作用**：只读工具允许真跑，**所有写操作与异步队列提交工具（删改入柜、测肤任务入队、深度报告/肌肤日记生成、写记忆、建闹钟、硬件指令）100% 被拦截在内存沙箱内**，返回确定性沙箱成功回执并记录完整调用参数，绝不污染 PG / Redis / Outbox / 硬件；
2. 支持单条线上 Trace / 本地快照一键重放，以及 `control` vs `candidate` 影子双跑对比报告（对比工具序列一致率、TTFT / 总耗时、Token 消耗与 Judge 胜率）。

## 二、TDD 实施步骤（先写红灯单测 `tests/eval/test_replay_and_shadow_sandbox.py`，再写实现）

### 1. 写副作用物理隔离包装器 `SideEffectFreeToolWrapper`（`eval/replay_and_shadow.py`）
- 判定规则：对任意 `Tool` 实例，凡满足 `getattr(tool, "read_only", False) is False` 或 `getattr(tool, "execution_mode", "") == "durable"` 或工具名属于 `{"mutate_skincare_cabinet", "analyze_image", "deep_research", "generate_skin_diary", "remember", "manage_reminder", "device_command"}`，一律判定为**受控写工具（Intercepted Write Tool）**；而 `query_weather`、`list_skincare_cabinet`、`retrieve_evidence`、`search_skincare_knowledge`、`check_runtime_status`、`load_skill` 保持真实只读执行。
- 包装后的受控写工具：
  - **100% 保留原工具的 `name`、`description`、`args_schema`、`should_defer`、`execution_mode`**（保证模型看到的 Schema 指纹与真实生产分毫不差！）；
  - 当模型调用该工具时，**绝不调用原工具的真实 `execute` / `prepare_task` / `on_task_submitted` / `runtime.submit_task`**！而是将 `{"tool_name": name, "arguments": clean_args}` 追加到沙箱 `recorded_writes` 列表，并按工具语义返回逼真的确定性沙箱 JSON（例如 `durable` 工具返回 `{"ok": true, "action": "submitted", "sandbox_mock": true, "task_id": "sandbox_task_...", "message_focus": ...}`；`mutate_skincare_cabinet(action="delete"|"replace")` 返回 `awaiting_confirmation` 确认卡回执；`remember` 返回 `{"ok": true, "status": "stored", "sandbox_mock": true}`）。
- 提供 `wrap_registry_for_sandbox(registry: ToolRegistry) -> tuple[ToolRegistry, list[dict[str, Any]]]`：原地或克隆包装注册表中所有工具并返回写操作审计记录列表。

### 2. 单点 Trace 沙箱重放器（`replay_snapshot`）
- `async def replay_snapshot(snapshot: Mapping[str, Any], *, main_agent: Any, llm: Any, mini_llm: Any | None = None) -> dict[str, Any]`：
  - 输入结构支持本地快照或从 Langfuse 拉取的 Trace 快照（含 `user_input`、`history`、`warm_context`、`has_media`）；
  - 在挂载 `SideEffectFreeToolWrapper` 的 `MojingSessionLoop` 中重放，采集并返回：`reply_text`、`tool_calls`（顺序与参数）、`intercepted_writes`、`ttft_ms`、`elapsed_ms`、`input_tokens`、`output_tokens`。

### 3. 影子流量双跑对比器（`run_shadow_comparison`）
- `async def run_shadow_comparison(snapshots: Sequence[Mapping[str, Any]], *, main_agent: Any, control_llm: Any, candidate_llm: Any, judge_llm: Any | None = None, candidate_extra_system_prompt: str = "") -> dict[str, Any]`：
  - 对每条快照并发或顺序在 `control` 与 `candidate` 上各跑一次零副作用沙箱重放；
  - 汇总输出对比指标：
    - `total_cases`
    - `tool_sequence_agreement_rate`（新旧版本工具调用序列一致率）
    - `control_ttft_p50_ms` / `candidate_ttft_p50_ms`、`control_avg_tokens` / `candidate_avg_tokens`
    - （传入 `judge_llm` 时）调用 `evaluate_turn_binary_cot` 对比 `control_pass_rate` vs `candidate_pass_rate` 及每条差异明细。
- 提供 CLI 入口：`python eval/replay_and_shadow.py --input-jsonl eval/regression/production_bad_cases.jsonl --limit 3 --out-json /tmp/shadow_check.json`。

## 三、验收标准

1. 新增 `tests/eval/test_replay_and_shadow_sandbox.py`：构造带真实间谍钩子（若误调真实写工具则立即 `AssertionError("Real side effect leaked!")`）的写工具集，验证所有 7 个写/异步工具在沙箱重放与 Shadow 双跑中 **100% 零真实副作用泄漏**，同时只读工具正常返回数据，且 Schema 指纹与原工具 100% 一致。
2. `pytest tests/eval/test_replay_and_shadow_sandbox.py -q` 100% 通过。
