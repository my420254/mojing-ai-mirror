# Ticket 03: 生产级多轮 Trace 重放、真实 Token 计量与离线飞轮 Langfuse 直连/晋升 CLI

Status: resolved
Depends-On: issues/02-end-to-end-message-feedback-api-bridge.md
Spec: `/home/yang/mojing/.scratch/adr-0010-production-ci-cd-and-stateless-agentops/spec.md`

## 一、目标与边界

彻底修复 `eval/replay_and_shadow.py` 多轮历史崩溃与字数估算假 Token 统计，补齐 `--trace-id` 直连 Langfuse 单点重放、`--with-judge` 影子胜率对比，以及 `eval/run_offline_sample_flywheel.py` 的 `--from-langfuse-hours` 线上拉取与 `promote` 候选晋升工具。

## 二、TDD 实施步骤（先写红灯单测 `tests/eval/test_production_replay_and_flywheel_promotion.py`，再写实现）

### 1. 真实 API Token 聚合与多轮历史重放修复（`Mojing/runtime/session_loop.py` & `eval/replay_and_shadow.py`）
- 在 `Mojing/runtime/session_loop.py` 的 `MojingSessionLoop`：
  - 初始化 `self.last_usage: dict[str, int] = {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0}`；
  - 在 `run()` 每次调用开始时重置当轮计数器，并在消费流式 `AssistantMessageChunk`（及聚合后的 `full_msg`）时提取真实 `usage_metadata`（注意同一个流式 step 若仅尾包带 `usage_metadata` 或逐 chunk 增量携带，按 `full_msg.usage_metadata` 在每轮迭代收尾累加一次，防止重复翻倍计数！），存入 `self.last_usage`。
- 在 `eval/replay_and_shadow.py`：
  - 修复多轮历史构造：遍历 `snapshot.get("history") or []`，将 `role == "user"` 转为 `UserMessage(content=...)`、`role == "assistant"` 转为 `AssistantMessage(content=...)` 追加到 `loop.messages`（彻底删除错误的 `loop.session.add_message`）；
  - 删除 `input_tokens = max(1, len(user_input) + 50)` 字数估算假兜底！直接读取 `loop.last_usage` 的真实数值；
  - 新增 `fetch_langfuse_trace_snapshot(trace_id: str, *, client: Any = None) -> dict[str, Any]`（从 Langfuse API 读取指定 `trace_id` 的 `input`、`output`、`metadata` 还原为标准重放 `snapshot`），CLI 支持 `--trace-id <id>`（与 `--input-jsonl` 二选一）及 `--with-judge`（传入默认二元 CoT 裁判输出 `control_pass_rate` vs `candidate_pass_rate`）。

### 2. 离线飞轮直连 Langfuse 拉取与候选晋升（`eval/run_offline_sample_flywheel.py`）
- 新增 `fetch_recent_langfuse_traces(*, hours: int = 24, limit: int = 200, client: Any = None) -> list[dict[str, Any]]`：连接 Langfuse API（未配置凭证且未注入 `client` 时显式抛 `RuntimeError` 说明缺失的环境变量，严禁静默返回空列表假装成功），拉取最近 `hours` 小时的对话 Trace 转换为标准待评字典列表；CLI 支持 `--from-langfuse-hours <int>`（与 `--input-jsonl` 二选一）。
- 新增 `promote_candidate_to_regression(*, case_id: str, candidates_path: Path, regression_path: Path, expected_tools: list[str] | None = None, forbidden_tools: list[str] | None = None, forbidden_reply_substrings: list[str] | None = None, required_reply_substrings: list[str] | None = None) -> dict[str, Any]` 及 CLI `--promote-case-id <id>`：
  - 从 `candidates_pending_review.jsonl` 找到指定 `case_id`，组装符合 `production_bad_cases.jsonl` 必填契约的完整回归条目；
  - 先在临时副本上运行 `load_regression_cases` 与 `verify_regression_append_only` 校验无误后，原子写入目标 `regression_path` 并从 `candidates_pending_review.jsonl` 中移除该待审项。

## 三、验收标准

1. `PYTHONPATH=/home/yang/mojing/mojing_agent .venv/bin/python -m pytest tests/eval/ -q` 100% 通过（验证多轮 `history` 正确拼入上下文、真实 `usage_metadata` Token 精确计量、无 usage 时绝不伪造 `len+50`、候选晋升幂等且通过 Append-Only 校验）。
