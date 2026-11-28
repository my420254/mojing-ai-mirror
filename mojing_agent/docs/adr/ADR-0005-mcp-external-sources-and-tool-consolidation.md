# ADR-0005: 外部检索 FastMCP 边界、cron_schedule 合并、InjectedToolArg 注入与锚点压缩

- **Status**: Partially Superseded by [ADR-0008](./ADR-0008-three-tier-memory-and-single-agent-convergence.md)（Decision 1/2/4 保持有效；Decision 3 未启用的 FastMCP 外部源包装层已下线，统一走进程内 `ToolExecutionRuntime`）
- **Date**: 2026-11-18

## Context
1. 主对话侧此前将定时创建拆成 `cron_add_once` / `cron_add_interval` / `cron_add_cron` 3 个重叠工具，且业务工具普遍依靠共享实例上的 `set_context()` 维护 `tenant_key` / `session_key`；并发复用或模型自填参数时存在跨租户状态污染与契约脆弱隐患。
2. 外部只读数据源（实时天气 `VolcengineWeatherSearchService`、SkinVault 药理 RAG `SkinVaultRetriever`）直接耦合在进程内工具类里，缺少符合 MCP 协议（`readOnlyHint` / `openWorldHint` / Streamable HTTP）的标准服务与统一超时/故障关闭边界。
3. `ContextCompressor` 此前只做按轮边界截断，缺少多周期保留约束与ID的锚点迭代摘要，也缺乏探针回归验证手段。

## Decision
1. **工具合并与冻结评测兼容**：主对话定时创建统一合并为 `cron_schedule(mode="once"|"interval"|"cron")`（`Mojing/tools/cron_tools.py`）；禁止篡改 `eval/golden/*.py`，改由 `eval/scoring.py` 将黄金集旧期待（`cron_add_once` / `cron_add_cron`）严格映射到 `cron_schedule` + 对应 `mode` 校对。
2. **`InjectedToolArg` 与运行时强制剥离**：敏感上下文参数（如 `tenant_key`、`session_key`）以 `Annotated[str, InjectedToolArg]` 声明并从 `tool.parameters`、`to_openai_schema()` 及 `eval/_schemas.py` 隐去；`ToolExecutionRuntime.invoke` 先剥离模型传入的同名字段，再从可信 `runtime_context` / 回退上下文注入，杜绝模型伪造跨租户越权。
3. **外部数据源 FastMCP 与交易门禁分层**：在 `Mojing/mcp/external_sources_server.py` 使用 FastMCP 暴露 `mojing_weather_query` 与 `mojing_skinvault_search`（支持 Streamable HTTP 无状态 ASGI 与进程内直连），经 `ExternalMCPHub`（`trust_env=False`、显式超时与 fail-closed `ToolResult(ok=False)`）接入 `QueryWeatherTool` 与 `SearchSkincareKnowledgeTool`；写库/资格门禁/硬件控端仍留在进程内受 `ToolLifecycle` 管控。
4. **锚点迭代摘要与不变量优先**：`ContextCompressor` 生成 4 段结构化 `summary_text` 并按 `(tenant_key, session_key)` 增量合并且不改变 `result.current`（保护 `SessionStore.history_offset` 与 `tool_calls/ToolMessage` 配对）；`_llm` 摘要超时或结构异常时回退规则锚点提取并显式标注 `summary_mode="extractive_fallback"` 与 `summary_error`。

## Consequences
- 优点：主对话暴露工具从 19 个减至 17 个且无隐藏租户字段；外部只读源具备标准 MCP 边界与代理隔离；多轮长会话过敏源与档案 ID 不再随窗口滚动 silently 丢失。
- 代价：其余尚未迁移工具（如 `skincare_cabinet`、`device_command` 等）仍保留 `set_context()`，需在后续迭代按同一模式逐批收敛。

## Confirmation
- `tests/agent/test_cron_schedule_and_injected_args.py`（Hypothesis 边界、`InjectedToolArg` 隐藏与防伪造注入、8 租户共享实例并发隔离、`eval.scoring` 模式映射）
- `tests/mcp/test_external_sources_mcp.py`（FastMCP annotations、Streamable HTTP ASGI + 毒化代理环境下 `trust_env=False` 验证、fail-closed 与并发隔离）
- `tests/agent/test_anchored_compression_and_probes.py`（多周期锚点合并、跨租户隔离、LLM 超时显式降级与防遗忘护栏、Probe A/B 与工具配对 Hypothesis 不变量）
