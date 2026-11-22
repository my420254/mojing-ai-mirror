---
trigger: glob
globs: "**/*.py"
---

# `mojing_agent` 编码红线

- 运行/重启与验收命令统一听技能 `mojing-verify-and-debug`；领域边界见 [CONTEXT.md](../../CONTEXT.md)，架构决策见 [docs/adr/](../../docs/adr/)，阶段计划见 [docs/STEP5_ENGINEERING_STANDARDS_AND_PLAN.md](../../docs/STEP5_ENGINEERING_STANDARDS_AND_PLAN.md)。

## 改动必守边界
- **不破坏既有工具与门禁接口**：业务工具保持 `needs_followup=True`（`UnloadSkillTool` 为 `False`），不擅自改已有工具名；门禁在 `Mojing/harness/tool_gates.py` 维护；写工具保持幂等与 `uncertain_after_timeout`（禁止超时自动重试）。
- **硬规则与模型职责分离**：资格门禁、日配额阈值、固定失败引导文案写在代码常量里（见 ADR-0003）；`CabinetQueryError` / `DiaryQueryError` / `ReportQueryError` / `*_persist_failed` 必须显式暴露，禁止假装成功或返回空柜。
- **预算与 KV 前缀缓存**：单轮预算为 `max(16384, MOJING_TURN_TOKEN_BUDGET, 默认 131072)`；稳定前缀不放时间戳或动态字段，`leak_canary` 只放动态尾部；严禁打印 `.env`、DSN、手机号、验证码、租户 UUID、session id 或签名 URL。
- **外部 HTTP 与位置**：外部请求设显式 `timeout` 且 `trust_env=False`；禁止硬编码城市坐标表或假设用户固定位置。
- **冻结评测与主对话编排**：不篡改 `eval/golden/*.py`，重跑基准须指定独立 `--out`，不拿 `held_out_blind_cases.py` 调 Prompt；主对话已收口至 `turn_orchestrator.py` + `MojingSessionLoop`（`conversation_graph.py` 已下线删除），新增逻辑不得再引入主对话 LangGraph。
- **自研底座唯一来源（严禁混用烂兼容）**：能用自研就用自研，**严禁在 `Mojing/` 中引入或混用 `langchain_core` 消息/模型/工具基类，严禁保底兼容与 `import ... as ...` 别名桥接**。消息类型统一从 `Mojing.llm.messages` 导入，模型基类统一从 `Mojing.llm.base` 导入，工具基类与 `InjectedToolArg` 统一从 `Mojing.tools.base` 导入。

## 工程设计纪律（仅约束新代码与改动范围，不为了风格扫无关旧代码）
- **成熟包优先与对外边界校验**：**新的对外边界**入参/出参用 Pydantic v2 显式建模，禁止手写层层 `dict.get`；现有工具回执与库里 JSON 不为了这条去重构。
- **控制流清晰度**：**新的对外边界**或多阶段任务流优先用显式状态枚举/步骤函数拆分，避免无意义的三层以上嵌套 `if/else`；但像天气捷径那 4 项显式判断保持直白条件判断，不要强行收成状态转移表，Outbox 状态已在 SQL 中亦不另造状态机。
- **FastAPI 异步卫生**：真异步 I/O 用 `async def`，同步阻塞或 CPU 密集用普通 `def` 交线程池；模型与存储客户端在容器生命周期复用（如 `AsyncOpenAI`、`psycopg_pool`、Redis），禁止在业务函数内新建全局连接。

```python
# 错误：吞错或返回假成功
try:
    await repo.save(...)
except Exception:
    return {"ok": True}

# 正确：保留原因并显式返回失败结构
try:
    await repo.save(...)
except Exception as exc:
    logger.warning("cabinet save failed: {}", exc)
    return TaskExecutionResult.failed("cabinet_save_failed", summary="护肤柜写入失败，不要说已经加入护肤柜。")
```

## 测试与验收边界（4 行）
1. **先失败的测试听 `test-driven-development`**：离线模型用现有可编程 Stub（不连真实 LLM，不引入新测试框架），断言必须穿透真实 `ToolExecutionRuntime`、`TurnDuplicateToolCallGate`、`verify_turn_factuality`、`OutboxDispatcher` 等核心逻辑，禁止单点浅 Mock 假绿。
2. **边界与反证听 `boundary-and-stress-testing` 第五节**：完工前人工改反一处拒绝条件，这条测试必须变红；不安装额外变异测试框架。
3. **反降标红线**：禁止在 diff 中新增 `pytest.mark.skip` / `# noqa` 压错、删减或弱化已有断言、或悄悄放宽配额/超时阈值来凑绿灯。
4. **跑哪条命令听 `mojing-verify-and-debug`**：不在此文件另写命令表。
