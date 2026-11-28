# Ticket 02: 隐式负反馈挖掘（相邻轮重述检测）与 A/B 测试业务代理指标闭环

Status: resolved
Depends-On: issues/01-append-only-regression-suite-and-release-gate.md
Spec: `/home/yang/mojing/.scratch/adr-0009-agentops-closed-loop/spec.md`

## 一、目标与边界

补齐稳定运行期与灰度期的隐式信号与业务代理指标（Proxy Metrics）：
1. 除了显式说“不对/说错了”，当用户**连续两轮用高度相似的表达重复追问同一意图**（说明上一轮没听懂或没答好）时，零 LLM 成本自动识别并回溯标记上一轮 Trace；
2. 为 `ab_experiment.py` 与 `llm_obs.py` 补齐按实验桶（`experiment, variant`）聚合的 4 类核心业务代理指标：**显式纠错率、重复追问重述率、中途打断放弃率（`cancelled`）、用户点踩率（Thumbs Down）**，并接入 `langfuse_bad_case_miner.py` 漏斗。

**硬边界**：热路径计算必须纯内存 $O(1)$（单次 $< 1\text{ms}$），零外部网络阻塞。

## 二、TDD 实施步骤（先写红灯单测 `tests/infra/test_implicit_feedback_and_ab_metrics.py`，再写实现）

### 1. 相邻轮重述意图检测（`Mojing/infra/ab_experiment.py`）
- 新增纯函数 `is_query_reformulation(prev_query: str, curr_query: str, *, threshold: float = 0.60) -> bool`：
  - 边界过滤：任一为空、有效去标点长度 `< 4`、或属于简短礼貌/确认短语（如“好的”“谢谢”“知道了”“继续”“嗯嗯”），一律返回 `False`；
  - 完全相同字符串（`clean_prev == clean_curr` 且长度 $\ge 4$）直接返回 `True`；
  - 复用 `Mojing.rag.zh_tokenizer.tokenize_zh` 提取实词集合 + 字符 2-gram 集合，计算加权 Jaccard 相似度（例如 `0.5 * token_jaccard + 0.5 * char_bigram_jaccard`）：若达到 `threshold`（默认 `0.60`）且未切换核心否定/不同实体（如“查上海天气” vs “查北京天气”地名不同不误判为重述！需检查若两边包含不同城市或不同明确数字时不误报），返回 `True`。

### 2. 跨轮回溯打标与 A/B 代理指标聚合（`Mojing/infra/eval_rubrics.py`、`Mojing/infra/llm_obs.py`、`Mojing/api/turn_runner.py`）
- **`Mojing/infra/eval_rubrics.py`**：
  - `SCORE_CONFIG_SPECS` 新增 `"user_reformulated_next_turn"`（`BOOLEAN`）与 `"user_thumbs_up_down"`（`BOOLEAN`：`1`=点赞，`0`=点踩）；
  - 扩展会话滑窗缓存（保持线程安全与 `2048` 容量上限，兼容原有 `record_session_turn_and_backlink_correction` 签名并新增可选参数 `current_user_message: str = ""` -> 返回字典或保持原返回值兼容旧测试，新增辅助函数 `detect_and_backlink_session_signals(...)`）：
    - 若检测到 `user_reformulated` 且存在上一轮 `prev_tid`：自动调用 `telemetry.score_trace_by_id(prev_tid, ...)` 打上 `"user_reformulated_next_turn": (0, "BOOLEAN", ...)`！
- **`Mojing/infra/llm_obs.py`**：
  - 扩展 A/B 业务代理事件统计与快照读取函数 `snapshot_ab_proxy_metrics() -> dict[tuple[str, str], dict[str, int]]`（支持记录 `exposure`、`user_correction`、`query_reformulation`、`turn_abandoned`、`thumbs_up`、`thumbs_down`）；
  - 新增 `record_user_feedback(telemetry, *, trace_id: str, session_id: str = "", rating: str, comment: str = "", ab_variants: Mapping[str, str] | None = None) -> bool`：当 `rating in {"down", "thumbs_down", "0", "dislike"}` 时向 Langfuse 回写 `"user_thumbs_up_down": (0, "BOOLEAN", comment)` + `"failure_taxonomy": ("incomplete_or_evasive", ...)`，并累加对应实验桶的 `thumbs_down` 计数。
- **`Mojing/api/turn_runner.py`**：
  - 当回合 `outcome == "cancelled"`（用户中途打断放弃）时，对当前 `ab_variants` 调用 `observe_ab_tool_event(exp_name, var_name, "turn_abandoned")`；
  - 当检测到相邻轮重述时，调用 `observe_ab_tool_event(exp_name, var_name, "query_reformulation")` 并异步触发回链打标。

### 3. 联动 `eval/langfuse_bad_case_miner.py`
- 在 `classify_trace_bad_case` 的 Funnel 1 中新增：
  - `_bool("user_thumbs_up_down") is False` -> `P0:user_thumbs_down`（`P0_CRITICAL`）
  - `_bool("user_reformulated_next_turn") is False` -> `P1:user_reformulated_query_next_turn`（`P1_DEGRADED`）

## 三、验收标准

1. 新增 `tests/infra/test_implicit_feedback_and_ab_metrics.py` 覆盖：同义重述命中、“上海天气 -> 北京天气”换实体不误判、短确认词不误判、跨轮 `prev_tid` 自动回写 `user_reformulated_next_turn=0`、中途 `cancelled` 计入实验桶 `turn_abandoned`、点踩计入 `thumbs_down` 且被 `classify_trace_bad_case` 升为 `P0_CRITICAL`。
2. 存量 `tests/infra/test_eval_rubrics.py` 与 `tests/infra/test_convergence_03_langfuse_and_flywheel.py` 100% 原样通过。
