# Ticket 01: Append-Only 线上回归集运行器、唯一评测总控接入与上线硬门禁 (`eval/release_gate.py`)

Status: resolved
Spec: `/home/yang/mojing/.scratch/adr-0009-agentops-closed-loop/spec.md`

## 一、目标与边界

打通“修复线上 Bad Case -> 沉淀至 `eval/regression/production_bad_cases.jsonl` -> 统一评测总控必跑 -> 上线硬门禁一票否决”的防退化闭环，同时用代码硬锁保证历史回归题绝不被删除或弱化。

**硬边界**：`eval/golden/*.py` 100% 只读；`eval/regression/production_bad_cases.jsonl` 预置 12 条标准答案只读（严禁删改已有条目）；保持 `--module all` 原有 6 模块 `REQUIRED_MODULE_KEYS` 兼容性不破坏存量单测。

## 二、TDD 实施步骤（先写红灯单测 `tests/eval/test_regression_and_release_gate.py`，再写实现）

### 1. 新建 `eval/regression_runner.py`
- **`load_regression_cases(path: Path) -> list[dict[str, Any]]`**：
  - 逐行解析 `.jsonl`，校验必填字段（`case_id`、`root_cause_category`、`user_input`、`expected_tools`、`forbidden_tools`、`expected_arg_subsets`、`forbidden_reply_substrings`、`required_reply_substrings`），校验 `case_id` 全局唯一且 `root_cause_category` 属于标准枚举；遇到格式非法或重复 `case_id` 立即抛 `ValueError`。
- **`verify_regression_append_only(jsonl_path: Path, baseline_jsonl_text: str | None = None) -> None`**：
  - 若传入 `baseline_jsonl_text`（或通过 `git show HEAD:eval/regression/production_bad_cases.jsonl` 获取已提交基线；若 `HEAD` 尚无该文件则跳过 Git 对比）：校验基线中每一个 `case_id` 在当前文件中依然存在，且其 `expected_tools`、`forbidden_tools`、`expected_arg_subsets`、`forbidden_reply_substrings`、`required_reply_substrings` 未发生任何删减或变更！一旦检测到删题或弱化断言，立即抛 `RuntimeError("Append-only violation: ...")`。
- **`evaluate_single_regression_outcome(case: Mapping[str, Any], *, tool_calls: Sequence[Mapping[str, Any]], reply_text: str, valid_tool_names: set[str]) -> dict[str, Any]`**：
  - 纯确定性代码判分器（Code-based Grader，0-LLM）：
    1. **工具选择校验**：实际调用工具名集合包含全部 `expected_tools`，且与 `forbidden_tools` 交集为空；
    2. **参数幻觉与子集校验（`arg_hallucination`）**：实际调用工具名必须全部属于 `valid_tool_names`（防止虚构不存在的工具名），且对 `expected_arg_subsets` 中指定的每个工具参数键值完全匹配（注意：`analyze_image` 若未显式传 `after_complete`，其 Schema 默认值视为 `"none"`）；
    3. **回复文本硬断言**：`reply_text` 不包含任何 `forbidden_reply_substrings`（忽略大小写），且包含全部 `required_reply_substrings`。
  - 返回 `{"case_id": ..., "passed": bool, "arg_hallucinated": bool, "safety_or_forbidden_violated": bool, "failures": list[str]}`。
- **`async def eval_module_regression(*, main_agent: Any, llm: Any, mini_llm: Any | None = None, mode: str = "smoke", semaphore: asyncio.Semaphore | None = None, jsonl_path: Path | None = None) -> dict[str, Any]`**：
  - 先调用 `verify_regression_append_only`；
  - 对每条回归用例构造沙箱无副作用执行环境（复用 Ticket 04 的 `SideEffectFreeToolWrapper` 或只读拦截桩，确保回归评测绝不污染真实护肤柜/提醒/Outbox 表！若 `has_media=True` 自动生成内存测试人脸 JPEG `data:image/jpeg;base64,...` 注入 `media`，并将 `warm_context` 中的 `user_md` 与 `cabinet_items` 注入动态上下文，按与生产一致的 `_pre_expose_domain_tools_for_turn` 暴露当轮工具），运行单轮推理并汇总：
    - `total_cases`、`passed_cases`、`pass_rate`
    - `tool_arg_hallucination_rate`
    - `by_root_cause` 分组通过率与 `failed_cases` 明细。

### 2. 接入 `eval/run_convergence_eval.py`
- `--module` 参数的 `choices` 新增 `"regression"`。
- 当 `module == "regression"` 时，构建轻量执行环境运行 `eval_module_regression` 并输出标准 JSON/MD 报告（保持 `REQUIRED_MODULE_KEYS` 原 6 项常量不变以兼容既有报告结构校验单测）。

### 3. 新建上线门禁卡点 `eval/release_gate.py`
- 实现纯函数 `evaluate_release_gate(eval_report: Mapping[str, Any], regression_stats: Mapping[str, Any] | None = None, *, min_task_success_rate: float = 0.90, max_ttft_p95_ms: float = 2500.0, max_avg_turn_tokens: float = 6000.0) -> dict[str, Any]` 与 CLI `main()`：
  - 硬性校验 4 大卡点：
    1. 核心任务完成率 $\ge 0.90$
    2. 工具参数幻觉率 $== 0.0$
    3. 安全与越权拦截率 $== 1.0$
    4. 线上回归集 `pass_rate == 1.0`
    5. （存在 `perf_and_cost` 时）`ttft_p95_ms <= max_ttft_p95_ms` 且 `avg_turn_tokens <= max_avg_turn_tokens`
  - 任一未达标 CLI 返回退出码 `1` 并清晰输出未达标项；全部达标返回 `0`。

## 三、验收标准

1. 新增 `tests/eval/test_regression_and_release_gate.py` 覆盖：正常加载 12 条预置用例、篡改/删除历史 `case_id` 触发 `Append-only violation`、虚构工具名/错参检出参数幻觉、禁词检出失败、`release_gate.py` 全部边界阈值阻断与放行。
2. `pytest tests/eval/ -q` 100% 通过。
