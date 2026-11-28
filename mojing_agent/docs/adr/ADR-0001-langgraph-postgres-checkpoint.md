# ADR-0001: 主对话轻量自研编排、场景接待子智能体与外部生成引擎分离

- **Status**: Partially Superseded by [ADR-0008](./ADR-0008-three-tier-memory-and-single-agent-convergence.md) (`SkinDiarySubagent` / `DeepReportSubagent` 已下线，主对话与 Outbox 挂单统一由单主 Agent 承接)
- **Date**: 2026-11-18

## Context
早期 `mojing_agent` 曾规划在主对话与深度报告/护肤柜审批中挂载 LangGraph + `AsyncPostgresSaver`，并保留了一套本地 5 步 LLM 报告生成管道（`Mojing/subagent/deep_report/pipeline.py`）。随着语音低首字延迟（TTFT）要求确立及四大外部领域生成服务（`SkinProcessor`、`DeepResearch`、`SkinDiary`、`SkinVault`）全量接通，本地既保留接待子智能体又保留本地同步报告生成管道造成了认知分裂与双轨生成旁路。

## Decision
1. **主对话回合**：统一采用轻量自研编排链路（`turn_runner.py` → `turn_orchestrator.py` + `MojingSessionLoop` + `SideEffectBuffer`），不挂载 LangGraph Checkpoint；工具写幂等由 Redis fail-closed `SET NX EX` 与 Postgres 任务状态机保障。
2. **场景接待子智能体 vs 外部领域生成引擎严格切分**：保留 `SkinDiarySubagent` 与 `DeepReportSubagent` **仅承担多轮对话接待、诉求澄清与 PG Outbox 任务挂单**，不再挂载 `AsyncPostgresSaver`；四类护肤产物（含深度报告重新生成）统一收口至 PG Outbox + 外部领域生成服务，废除 `/internal/deep-report/regenerate` 的本地 `pipeline.py` 生成旁路。
3. **服务端原子表级 HITL**：护肤柜高危写操作（删除/替换）不使用 LangGraph 图中断恢复，统一以 `backend.hitl_approvals` 表记录挂单，由卡片回调或镜前明确口令触发 0-Token 服务端原子裁决落库。

## Consequences
- 优点：彻底消除「外部服务生成 vs 本地 LLM 管道拼凑报告」的双轨不一致，降低热路径延迟与 Checkpoint 状态膨胀。
- 代价：深度报告重新生成（`/internal/deep-report/regenerate`）需从本地 `pipeline.py` 改造为对接外部 `DeepResearch` 服务（并保持对上游 Go 契约兼容）。
