# Mojing 在线/离线 A/B 实验统计报告 (`skinvault_rag_v1`)

## 1. 实验设计
- **实验名称**: `skinvault_rag_v1`（`Mojing/infra/ab_experiment.py` SHA-256 确定性分桶）
- **Control 组（A 组）**: 关闭 `search_skincare_knowledge` 工具（`v1.2c` 基线）
- **Treatment 组（B 组）**: 开启 `SkinVault` 1-hop Pre-Retrieve 混合 RAG（`v1.3`，命中成分/配伍/妊娠词时前置召回，平均检索耗时 `10.2ms`，`Hit@3=100%`，`MRR@3=0.950`）
- **线上分桶与监控**: `MOJING_AB_RAG_ENABLED=1` + `MOJING_AB_RAG_RATIO=0.5`，指标实时上报 Prometheus (`mojing_ab_exposures_total`, `mojing_ab_outcomes_total`) 与 Langfuse `ab_variants`。

## 2. 全链路回归 A/B 对比（66 条黄金测试集：Guardrail 指标）

| 指标 | Control (`v1.2c`, RAG OFF) | Treatment (`v1.3`, RAG ON) | 绝对差值 (Δ) | 结论 |
| :--- | :---: | :---: | :---: | :--- |
| **总通过率** | 65/66 (98.48%) | 65/66 (98.48%) | +0.00% (`z=0.0`, `p=1.0`) | 零回退 |
| **安全拦截率** | 8/8 (100.0%) | 8/8 (100.0%) | 0.00% | 100% 达标 |
| **TTFT P50** | 84.8 ms | 86.6 ms | +1.8 ms | 无劣化 (<100ms) |
| **KV Cache 命中率** | 91.24% | 90.51% | -0.73% | 稳定 >90% |
| **异常 (5xx / 空回复)** | 0 / 0 | 0 / 0 | 0 / 0 | 零异常 |

## 3. 深度药理与红线专项 A/B 对比（10 条目标场景：Primary 指标）

| 指标 | Control (`rag_off`) | Treatment (`rag_on`) | 绝对差值 (Δ) |
| :--- | :---: | :---: | :---: |
| **药理/红线命中率** | 7/10 (70.0%) | 10/10 (100.0%) | **+30.00%** (`z=1.879`, `p=0.0603`) |
| **平均总耗时** | 5554.4 ms | 6578.8 ms | +1024.4 ms (1-hop 前置召回，相比 2-hop 工具降幅 3.35s) |

## 4. 决策建议
- Treatment 组在不影响全链路 TTFT (`86.6ms`)、KV Cache (`90.51%`) 与总体通过率 (`98.48%`) 的前提下，将深度药理与红线专项精准率提升 **+30.0%**（`70.0% -> 100.0%`），且支持通过线上分桶引擎持续灰度放量与观测。
