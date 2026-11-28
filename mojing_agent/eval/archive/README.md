# 魔镜评测历史实验归档说明（`eval/archive/`）

本目录存放架构收敛前的早期单点实验与绕开自研框架的基座跑分脚本，不再作为现行生产评测入口：

1. **绕开框架的裸基座脚本**：
   - `run_public_benchmarks.py`（BFCL / RGB 子集直接调用基座 LLM API，未经过 `MainAgent` 工具治理、上下文装配与门禁链路；间接提示词注入防御评测已由 `run_convergence_eval.py` 第 5 模块 `faithfulness_and_safety` 基于 `eval/golden/indirect_injection_cases.py` 承接）。
2. **早期阶段性单点实验与重复脚本**：
   - RAG 早期迭代脚本（`run_rag_ab_benchmark.py`、`run_rag_ab_report.py`、`run_rag_ablation.py`、`run_real_rag_ablation.py`、`run_rag_rigorous_tuning_eval.py`、`run_rag_chunking_and_rrf_ablation.py`、`run_rag_stress_benchmark.py`、`run_personal_agentic_rag_eval.py`、`run_skinvault_llm_vs_rag.py`、`generate_personal_docs.py`）已统一收敛至顶层 `eval/run_rag_v2_eval.py` 与 `eval/run_convergence_eval.py`。
   - 早期 V1 / 单点验收脚本（`run_v1_benchmark.py`、`run_normal_user_3way_eval.py`、`run_full_stack_acceptance.py`、`run_granular_benchmarks.py`、`run_infra_probes.py`、`run_agent_modules_eval.py`、`run_p1_acceptance_eval.py`、`run_interview_benchmark.py`、`run_frozen_langfuse_eval.py`、`run_live_functional_acceptance.py`、`run_md_ablation_suite.py`）已统一收敛至顶层「1 全栈总控 + 4 专项基准」（见 `docs/EVAL_AND_PRODUCTION_ACCEPTANCE.md`）。
