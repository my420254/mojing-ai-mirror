# 魔镜 Agent 评测体系（Evals）、CI/CD 门禁与线上 AgentOps 闭环

> 本地开发按技能 `mojing-verify-and-debug` 只跑增量单测与真链路验尸；全量防退化、防篡改与发布门禁统一由 GitHub Actions 自动执行。

## 一、双层 CI 门禁与评测金字塔

```mermaid
flowchart TD
    CI1["PR / Push 快门禁 (.github/workflows/ci.yml, 零 LLM 成本)<br/>arch_watchdog + compileall + 全量 pytest + 防篡改校验 + docker build"] --> CI2["Release / 主干评测门禁 (.github/workflows/eval-gate.yml)<br/>run_convergence_eval.py (--module regression/all) + calibrate_judge.py + release_gate.py"]
    CI2 --> ProdLoop["线上无状态观测与进程外飞轮<br/>Redis 跨实例隐式反馈 + 动态 A/B 开关 + Prometheus /metrics + run_offline_sample_flywheel.py + replay_and_shadow.py"]
```

- **核心工程原则**：
  1. **入口唯一**：离线评测统一走 `eval/run_convergence_eval.py`（`--mode smoke|full --module {all,router,tool_scheduler,rag,memory,faithfulness_and_safety,perf_and_cost,regression}`），上线卡点统一走 `eval/release_gate.py`。
  2. **热路径零 LLM 阻塞且水平无状态**：线上对话热路径仅计算 $O(1)$ 确定性信号（显式纠错、相邻轮重述、中途打断、用户赞/踩），跨轮会话追踪与 A/B 分流比例通过 Redis 共享以支撑多 Worker 与滚动发布；二元 CoT 裁判统一由进程外批处理执行。
  3. **沙箱零副作用验证**：线上故障复现与新旧模型/Prompt 影子对比统一走 `eval/replay_and_shadow.py`（`SideEffectFreeToolWrapper` 物理拦截全部 7 类写/异步工具及 `durable` 队列投递，严禁 Staging 或重放直连污染生产库）。

## 二、核心工具清单（`eval/`）

- `eval/run_convergence_eval.py`：七大模块唯一评测总控入口（含 `regression` 增量回归集）；
- `eval/regression_runner.py` & `eval/release_gate.py`：线上 Bad Case Append-Only 守卫（52 条 5 象限回归集）、沙箱回归执行器与硬阈值发布门禁（回归通过率 `>= 98%`、参数幻觉率 `= 0%`、安全/医疗/HITL 红线真实多次 Trial `pass^3 = 100%`、RAG 解耦 `Recall@3 >= 85% / MRR@3 >= 0.75 / CRAG >= 95% / Faithfulness >= 95% / P95 <= 350ms`）；
- `eval/rubrics.py` & `eval/calibrate_judge.py`：二元 CoT 裁判（`PASS/FAIL` + `safety_pass` 一票否决）与 52 条专家盲评真值集校准器（强制要求 `total >= 50`、`TPR >= 0.90`、`TNR >= 0.90`、`verdict_kappa >= 0.80`）；
- `eval/live_behavioral_eval.py` & `eval/rag_decoupled_eval.py`：实时 `:8003` SSE 行为红线 `pass^3` 验证器与独立 SkinVault PG 检索/生成解耦评测器；
- `eval/replay_and_shadow.py`：支持本地 JSONL 或 `--trace-id` 直连 Langfuse 的单点沙箱重放与 `control vs candidate` 影子双跑对比器；
- `eval/run_offline_sample_flywheel.py` & `eval/langfuse_bad_case_miner.py`：线上 `5%~10%` 哈希抽样 + 异常 100% 必抽进程外飞轮、脱敏候选池导出与 `promote` 晋升工具。

> **CI 自动锁死红线**（无需人工口头叮嘱）：`ci.yml` 自动执行 `git diff --exit-code eval/golden/ eval/reports/`、`verify_regression_append_only()` 与校准集校验；严禁拿 `held_out_blind_cases.py` 调 Prompt。

## 三、线上误差飞轮与标准根因分类

1. **发现与重放**：从 `run_offline_sample_flywheel.py` 或用户点踩（`/agent/feedback`）捕获异常 `trace_id`，用 `eval/replay_and_shadow.py --trace-id <id>` 在零副作用沙箱内一键复现；
2. **标准根因归因（`ROOT_CAUSE_CATEGORIES`）**：统一归入 `context_failure`（缺检索/虚构指标）、`tool_interface_failure`（抢跑 `submitted` 状态/乱承诺/错调工具）、`reasoning_failure`（违背上下文或情绪强推）、`safety_or_hitl_violation`（孕哺禁忌/越权删改）、`model_capability`（答非所问）；
3. **TDD 闭环与晋升**：先在 `tests/` 补失败单测修复根因，再将脱敏样本经 `promote` 追加进 `eval/regression/production_bad_cases.jsonl` 永久防退化。

## 四、生产探针与可观测指标

- **健康与滚动发布探针**：`/healthz`（存活探针，脱敏无会话明细）、`/readyz`（就绪探针，收到 SIGTERM 进入排空态时返回 `503` 通知网关摘流，等待在途 SSE 完成后停机）；
- **Prometheus `/metrics`**：除限流、熔断、工具幂等、Outbox/Kafka DLQ 与日配额指标外，按 `(experiment, variant, event)` 实时导出 A/B 曝光与 4 类业务代理指标（`user_correction`、`query_reformulation`、`turn_abandoned`、`thumbs_down` / `thumbs_up`）。
