# 04: 清理未通电的伪 MCP 旁路代码，全量收口至进程内原生 ToolExecutionRuntime

Status: resolved
Type: task
Blocked by: 03

## 目标

落实 `ADR-0008` Decision 4：清理 `.env` 与生产从未启用的 `Mojing/mcp/` 死分支，使全仓工具统一走零跨进程序列化损耗的原生 `ToolExecutionRuntime` + `InjectedToolArg`。

## 具体改动清单

1. **移除业务工具与装配层中的 `mcp_hub` / `device_mcp_hub` 死分支**：
   - 修改 `/home/yang/mojing/mojing_agent/Mojing/api/composition/infrastructure.py`、`agents.py`、`container.py` 及 `/home/yang/mojing/mojing_agent/Mojing/api/server.py`（若有 `mcp_hub.close()` 等生命周期调用）：移除 `mcp_hub` 与 `device_mcp_hub` 字段、环境变量读取及透传。
   - 修改以下 4 个工具类，移除 `mcp_hub` 构造参数与 `if self._mcp_hub is not None:` 死分支（**严禁改变这 4 个工具的 `name`、`description` 与 `args_schema` 字段，确保 OpenAI Schema 指纹零变化！**）：
     - `Mojing/tools/weather.py` (`QueryWeatherTool`)
     - `Mojing/tools/search_skincare_knowledge.py` (`SearchSkincareKnowledgeTool`)
     - `Mojing/tools/device_command.py` (`DeviceCommandTool`)
     - `Mojing/tools/device_status.py` (`DeviceStatusTool`)
2. **删除未使用的 `Mojing/mcp/` 目录**：
   - 删除 `/home/yang/mojing/mojing_agent/Mojing/mcp/` 整个目录。

## TDD 与测试验收

1. 删除已退役模块的专属测试 `tests/mcp/test_external_sources_mcp.py`（如 `tests/mcp/` 为空则一并清理目录）。
2. 按 `spec.md` 白名单更新 `tests/api/test_composition_startup_contract.py`、`tests/agent/test_e2e_root_cause_fixes.py`、`tests/agent/test_weather_followup_and_location_placeholder.py` 中传入 `mcp_hub` 的 4 处旧单测调用，改为验证原生 Service / HTTP 客户端调用与 fail-closed 行为。
3. 运行 `grep -rn "mcp_hub\|ExternalMCPHub\|Mojing\.mcp" Mojing/ tests/` 确认零残留。
4. 运行：`PYTHONPATH=/home/yang/mojing/mojing_agent ./.venv/bin/python -m pytest tests/api/test_composition_startup_contract.py tests/agent/test_e2e_root_cause_fixes.py tests/agent/test_weather_followup_and_location_placeholder.py -q` 全绿。

## Comments
