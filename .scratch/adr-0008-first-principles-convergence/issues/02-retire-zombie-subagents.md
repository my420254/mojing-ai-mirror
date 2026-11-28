# 02: 清理运行时僵尸 Subagent 装配（纯粹化单主 ReAct Agent）

Status: resolved
Type: task
Blocked by: 01

## 目标

落实 `ADR-0008` Decision 2：移除自 ADR-0002 下线 `subagent_dispatch` 后不再承接任何真实对话流量的僵尸子智能体装配，保留 `Mojing/subagent/cabinet_hitl.py` 持久态硬 HITL 裁决。

## 具体改动清单

1. 检查 `/home/yang/mojing/mojing_agent/Mojing/api/composition/agents.py`、`sessions.py`、`background.py`、`container.py` 以及 `Mojing/api/` 路由层对 `SkinDiarySubagent`、`DeepReportSubagent`、`SubagentStore` 的实际引用：
   - 若确认无任何活跃 HTTP 路由或主对话入口调用 `subagent_store`，从 `agents.py`、`sessions.py`、`background.py`、`container.py` 中移除 `SkinDiarySubagent`、`DeepReportSubagent`、`SubagentStore` 的运行时实例化与后置 hook 注册。
   - 清理未被引用的僵尸子智能体目录（`Mojing/subagent/skin_diary/`、`Mojing/subagent/deep_report/` 及仅服务于它们的空壳基类，**注意**：若 `Mojing/tools/skin_diary_generation.py`、`Mojing/tools/deep_research.py` 或 `executors/` 复用了其中的纯数据 context 辅助函数，须先将该纯函数内迁至对应 `Mojing/services/` 或 `Mojing/tools/` 再删除死目录，严禁破坏 `generate_skin_diary` 与 `deep_research` 工具功能！）。
   - **严禁触碰** `Mojing/subagent/cabinet_hitl.py`（护肤柜 0-Token 服务端硬 HITL 裁决核心模块）。

## TDD 与测试验收

1. 运行 `.venv/bin/python -m compileall -q Mojing` 确认零悬空 import。
2. 运行：`PYTHONPATH=/home/yang/mojing/mojing_agent ./.venv/bin/python -m pytest tests/runtime/test_deep_report_and_cabinet_hitl.py tests/api/test_composition_startup_contract.py -q` 全绿，确保 `generate_skin_diary`、`deep_research` 与护肤柜 HITL 100% 正常。

## Comments
