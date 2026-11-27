# 魔镜 Agent 评测体系（Evals）与可观测指标

> 测试命令、服务重启与健康探针按技能 `mojing-verify-and-debug` 的判断表执行；本文件约定自研架构评测主入口、冻结样本红线、误差飞轮与已导出监控规则。早期单点实验与裸基座脚本已统一归档至 `eval/archive/`。

## 一、自研架构评测金字塔（1 总控 + 4 专项）

```mermaid
flowchart TD
    EvalL1["第1层: 确定性契约与门禁单测<br/>pytest tests/ & bash script/run_arch_watchdog.sh<br/>go test -race ./... & npm run test:realtime"] --> EvalL2["第2层: 全栈自研架构六维总控<br/>eval/run_convergence_eval.py (smoke / full)<br/>路由 / 工具治理与Schema预算 / 混合RAG / 双轨记忆 / 注入防御 / Prefix Cache与TTFT"]
    EvalL2 --> EvalL3["第3层: 核心子系统专项消融基准<br/>run_router_benchmark.py (32黄金+84对抗)<br/>run_rag_v2_eval.py (54条PG混合检索+CRAG)<br/>run_memory_v2_benchmark.py (冲突覆盖+双时态)"]
    EvalL3 --> EvalL4["第4层: 概率端到端稳定性与零副作用验证<br/>run_v2_stability_eval.py (6画像12场景 pass^3 / 红线 pass^5 / World-State SHA-256 Diff)"]
```

- **评测第一性原理**：所有顶层评测必须直接检验本项目的**自研工程设计**（6 常驻渐进工具暴露与 Readiness/HITL 门禁、HOT/WARM/ATTENTION 三层上下文与火山 Prefix Cache、双文档与 `MemoryKeeper` 冲突覆盖、`<untrusted_external_content>` 间接注入隔离），不把裸调基座模型的通用公开集跑分混充系统能力。
- **轨迹评测原则**：通过 `eval/_schemas.py`（`load_active_tools()`）加载现行 `MainAgent` 纯净工具集，并通过 `eval/scoring.py` 双向工具归一化适配器无损兼容冻结黄金集中的历史工具名与合并后 `action` 槽位。

## 二、顶层评测入口、黄金集映射与冻结红线

- **1 个全栈架构六维总控入口**：
  - `eval/run_convergence_eval.py`（支持 `--mode smoke` 快速冒烟与 `--mode full` 全量基线，覆盖 `router`、`tool_scheduler`、`rag`、`memory`、`faithfulness_and_safety`、`perf_and_cost` 六大自研维度）。
- **4 个核心专项基准入口**：
  - `eval/run_router_benchmark.py` → `eval/golden/router_golden_cases.py`（32 条）+ `eval/golden/router_adversarial_cases.py`（84 条对抗泛化 + CPU P50/P95/P99 延迟）
  - `eval/run_rag_v2_eval.py` → `eval/datasets/rag_v2_comprehensive_cases.json`（54 条：覆盖 PostgreSQL `search_tsv` + GIN、`pg_trgm`、`pgvector` 混合检索、多租户隔离、CRAG 低置信门禁与 Faithfulness）
  - `eval/run_memory_v2_benchmark.py` → 对比双时态冲突覆盖、阳性过敏/孕哺红线召回与过期上下文过滤
  - `eval/run_v2_stability_eval.py` → `eval/golden/v2_persona_e2e_cases.py`（12 条 6 画像端到端稳定性评测：统计 `pass@3` / `pass^3`、红线 `pass^5`、SHA-256 World-State Diff 零副作用率与 `verify_turn_factuality` 事实对账）
- **误差飞轮与 Langfuse 同步辅助工具**：
  - `eval/_schemas.py`（现行主 Agent 工具 Schema 提取）、`eval/scoring.py`（确定性轨迹与合并工具 `action` 评分适配器）、`eval/langfuse_bad_case_miner.py`、`eval/run_prompt_iteration_experiment.py`、`eval/sync_langfuse_benchmarks.py`、`eval/reset_clean_test_env.py`。
- **冻结红线**：
  1. 严禁修改 `eval/golden/*.py` 任何历史冻结黄金集（含 `router_golden_cases.py`、`router_adversarial_cases.py`、`standard_golden_cases.py`、`scene_golden_cases.py`、`held_out_blind_cases.py`、`indirect_injection_cases.py`、`tool_trigger_cases.py`、`v1_system_golden.py`、`v2_persona_e2e_cases.py`）；
  2. 重跑基准做对比或冒烟验收时须指定独立 `--out`（或 `--out-prefix`），严禁覆盖 `eval/reports/` 中已存基线报告；
  3. 严禁拿 `held_out_blind_cases.py` 盲测样本调优 Prompt。

## 三、误差分析飞轮（Error Analysis Flywheel）

1. **抓 Trace**：按 `trace_id` 从当日 `script/run/logs/<YYYY-MM-DD>/local-agent.log` 或 Langfuse（`eval/langfuse_bad_case_miner.py`）拉取用户输入、上下文与工具结构化回执；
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
