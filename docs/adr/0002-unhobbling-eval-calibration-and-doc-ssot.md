# ADR-0002：2026.12 强模型 Unhobbling 减法、独立 TPR/TNR 评测校准与文档唯一事实源治理

- **Status**: Accepted
- **Date**: 2026-12-11
- **Context**: 魔镜三端系统已跑通核心功能与基础回归，但在对照 2026 年 9–12 月一线生产标准（Anthropic *Unhobbling Agent Harnesses* & *Demystifying Evals*、OpenAI *Code-Native Evals* & *Eval-Awareness*、Hamel Husain & Shreya Shankar 裁判校准、Martin Fowler *Durable Execution* & *Code Health*）审计后，识别出 4 项生产级短板：
  1. Judge 校准样本仅 24 条且未把独立 `TPR/TNR` 纳入硬门禁；
  2. 早期为弱模型编写的非安全硬编码意图路由会截断/污染多轮记忆上下文；
  3. 缺少 L2 MVP 并发压测与 Redis/Worker 故障注入实证；
  4. 历史 `.scratch/` 多轮旧工单目录与过时指南文件堆积，造成文档漂移并增加 AI 协作上下文噪声（Martin Fowler 2026.11 实证代码/文档健康度直接影响 22%–35% 维护成本）。

## Decisions
1. **A/B 数据驱动 Unhobbling 减法**：撤除非安全/非配额硬路由分支，在 20 轮多轮上下文场景下与旧实现做真实 A/B 对照；仅保留代码级物理硬护栏（0-Token HITL、医疗红线、配额 429、ADR-0001 单写者、跨租户隔离）。
2. **评测防假绿铁律**：`calibrate_judge.py` 强制要求样本 `≥ 50` 且同时满足 `TPR ≥ 0.90`、`TNR ≥ 0.90`、`Kappa ≥ 0.80`；红线用例强制统计真实多次 Trial 的 `pass^3 = 100%`；核心修复均需过 Mutation Check。
3. **文档激进减法与 SSOT 收敛**：清理已完结历史 `.scratch/` 目录与过时冗长指南；保护 `.scratch/mojing_ssot_gate.py`（CI 依赖）与冻结黄金验收标尺（迁入 `docs/GOLDEN_ACCEPTANCE_CASES.md`），统一以 `AGENTS.md`、`DEV_WORKFLOW.md`、`GLOSSARY-MAP.md` 与 `docs/adr/` 为唯一事实源。

## Consequences
- **正向**：消除多轮记忆割裂、彻底杜绝裁判放水假绿、补齐 L2 上线容灾实证、显著降低后续 AI 维护上下文噪声。
- **约束**：后续任何新增路由/工具必须先通过 A/B 证明优于原生强模型，禁止无数据支撑叠加脚手架。
