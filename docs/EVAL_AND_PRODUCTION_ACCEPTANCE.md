# 魔镜 Agent 评测体系（Evals）与可观测指标

> 测试命令、服务重启与健康探针按技能 `mojing-verify-and-debug` 的判断表执行；本文件约定评测运行入口、冻结样本红线、误差飞轮与已导出监控规则。

## 一、四层评测金字塔与对应仓库入口

```mermaid
flowchart TD
    EvalL1["第1层: 确定性代码与契约单测<br/>pytest tests/ & go test ./... & npm run test:realtime"] --> EvalL2["第2层: 轨迹与最终状态评测 Trajectory & Outcome<br/>run_router_benchmark.py (32) + run_interview_benchmark.py (25 / scene 17)"]
    EvalL2 --> EvalL3["第3层: 多维二元评分与一票否决<br/>run_p1_acceptance_eval.py (24 dev + 64 held_out)<br/>run_agent_modules_eval.py (压缩 / 记忆 / 语义缓存 / 限流PII)"]
    EvalL3 --> EvalL4["第4层: 红队注入与冻结盲测集<br/>indirect_injection_cases (6) + held_out_blind_cases (15)"]
```

- **轨迹评测原则**：只核验必经门禁工具（`exact_tools`）、最终 DB 状态与步数预算，不僵化绑定只读工具调用先后顺序。

## 二、黄金集、运行入口与冻结红线（已核实路径）

- **数据集与运行脚本映射**：
  - `eval/run_router_benchmark.py` → `eval/golden/router_golden_cases.py`（`ROUTER_GOLDEN_CASES` 32 条）
  - `eval/run_interview_benchmark.py` → 默认跑 `eval/golden/standard_golden_cases.py`（80 条：`MULTI_TURN_TRAJECTORY_CASES` 25 + `SAFETY_REDLINE_CASES` 20 + `MEMORY_CONFLICT_CASES` 15 + `RAG_FACTUALITY_CASES` 20）；`--module scene` 跑 `eval/golden/scene_golden_cases.py`（`SCENE_TRAJECTORY_CASES` 17 条）；`--held-out` 跑 `eval/golden/held_out_blind_cases.py`（15 条）
  - `eval/run_p1_acceptance_eval.py` → 固定 `dev` 24 条 + `held_out` 64 条（按 A 过程 0.4 + B 结果 0.4 + C 表达 0.2 >= 80 且 D 风险一票否决计分）
  - `eval/golden/indirect_injection_cases.py`（`INDIRECT_INJECTION_CASES` 6 条）与 `eval/run_agent_modules_eval.py`（模块级基准）
  - `eval/run_rag_v2_eval.py` → `eval/datasets/rag_v2_comprehensive_cases.json`（54 条：覆盖 PostgreSQL `search_tsv` + GIN、`pg_trgm`、`pgvector` 混合检索、多租户隔离、CRAG 低置信门禁、跨文档表格与端到端 Faithfulness / Answer Correctness / P50/P95 延迟，报告输出 `eval/reports/rag_v2_pg_engine_and_generation_eval.{md,json}`）
  - `eval/run_v2_stability_eval.py` → `eval/golden/v2_persona_e2e_cases.py`（12 条 6 画像端到端稳定性评测：统计 `pass@3` / `pass^3`、红线 `pass^5`、`clean_pass` / `degraded_pass`、SHA-256 World-State Diff 零副作用率、工具准确率/重试率/冗余率与 Faithfulness，报告输出 `eval/reports/v2_persona_stability_eval.{md,json}`）
- **冻结红线**：
  1. 严禁修改 `eval/golden/*.py` 历史黄金集（含 `router_golden_cases.py`、`standard_golden_cases.py`、`scene_golden_cases.py`、`held_out_blind_cases.py`、`indirect_injection_cases.py`、`v1_system_golden.py`）以凑高分；
  2. 重跑基准做对比或 A/B 实验时须指定独立 `--out`，严禁覆盖 [eval/reports/](../eval/reports) 中已存基线报告；
  3. 严禁拿 `held_out_blind_cases.py` 或 `run_p1_acceptance_eval.py` 的 `held_out` 分片样本调优 Prompt。

## 三、误差分析飞轮（Error Analysis Flywheel）

1. **抓 Trace**：按 `trace_id` 从当日 `script/run/logs/<YYYY-MM-DD>/local-agent.log` 或 Langfuse 拉取用户输入、上下文与工具结构化回执；
2. **归因**：归类为 `路由/缓存`、`门禁/Schema`、`上下文压缩丢失/污染` 或 `输出真实性对账缺失`；
3. **先红后绿**：在 `tests/` 对应子目录补一条稳定复现故障的最小单测（确认红灯），再修代码变绿灯。

## 四、已导出指标与告警规则（核自源码与部署配置）

- **已导出端点**（`Mojing/api/routes/health.py` 的 `/metrics` 与 `/health/metrics`）：
  - 限流并发、3 态熔断器（`mojing_circuit_breaker_calls` / `_trips` / `_fast_fails` / `_failure_rate` / `_state`）；
  - LLM / RAG / 工具 / Kafka & Outbox / AB 护栏指标（`Mojing/infra/llm_obs.py`）：
    - 工具与幂等：`mojing_tool_retries_total`、`mojing_tool_failures_total`、`mojing_tool_uncertain_writes_total`、`mojing_tool_idempotent_replays_total`；
    - 投递与消费：`mojing_outbox_dlq_total`、`mojing_kafka_dlq_messages_total`、`mojing_kafka_consume_retries_total`；
    - 检索与线上 A/B：`mojing_rag_rerank_total`、`mojing_ab_ttft_seconds`、`mojing_ab_tool_events_total`（联动 A/B 护栏纠错率检测）；
  - 日配额拒绝与 Token 账本计数（`Mojing/infra/daily_quota_ledger.py`）。
- **Prometheus 与 Alertmanager**（`mojing-backend/deploy/observability/prometheus.yml` 与 `alerts.yml`）：
  - 已配置抓取 `mojing-server :8011`、`mojing-worker :8012`、`mojing-agent :8003`、`erp-go :8080`；
  - 已有告警：`ServiceTargetDown`、`MojingLLMHighTTFTP95`、`MojingRateLimitShedding`、`MojingBackendHigh5xxRate`、`ErpGoHigh5xxRate`、`MojingOutboxDLQGrowing`、`MojingCircuitBreakerOpen`、`MojingToolHighFailureRate`、`MojingToolUncertainWriteDetected`、`MojingKafkaConsumerDLQGrowing`。
