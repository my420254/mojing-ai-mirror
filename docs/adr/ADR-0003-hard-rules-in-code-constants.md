# ADR-0003: 资格门禁、日配额阈值与失败引导文案固化在代码常量

- **Status**: Accepted
- **Date**: 2026-11-18

## Context
前置条件校验、每日频控阈值与落库失败提示若依赖系统提示词约束，模型在上下文受压或工具异常时容易擅自放行或回复“已生成/已加入”。

## Decision
1. 资格门禁与前置就绪检查（`Mojing/harness/tool_gates.py`、`Mojing/harness/readiness/`）、日配额阈值（`Mojing/infra/daily_quota_ledger.py` 默认测肤 `SKIN_ANALYSIS_DAILY_LIMIT_DEFAULT = 8` 次/日、护肤柜调研 `CABINET_RESEARCH_DAILY_LIMIT_DEFAULT = 20` 次/日）及固定失败引导文案写在代码常量与确定性门禁中。
2. 模型只负责基于确定性事实生成护肤分析正文；查询或持久化失败（`CabinetQueryError`、`DiaryQueryError`、`ReportQueryError`、`*_persist_failed`）必须显式暴露，禁止假装成功或返回空柜。

## Consequences
- 优点：业务硬红线和失败事实由代码确定性守住，不随 Prompt 改写漂移。
- 代价：调整阈值、门禁或错误提示文案时必须修改代码常量与对应单测（待补缺口：主对话文本层 `verify_turn_factuality` 对账尚未落地）。

## Confirmation
- 门禁与日配额单测：`tests/tools/test_mojing_tool_gates.py`、`tests/infra/test_daily_quota_and_token_ledger.py`。
- 失败显式暴露单测：`tests/runtime/test_completion_query_failure.py`、`tests/runtime/test_skin_diary_local_persist.py`、`tests/runtime/test_deep_report_persist_failure.py`、`tests/runtime/test_image_failure_copy.py`。
