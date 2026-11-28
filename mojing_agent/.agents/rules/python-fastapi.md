---
trigger: glob
globs: "**/*.py"
---

# `mojing_agent` 编码红线（第一性原理极简版）

- 启停、日志与验收命令统一按技能 `mojing-verify-and-debug` 执行；领域边界见 [GLOSSARY.md](../../GLOSSARY.md)，架构现状见 [docs/AGENT_ARCHITECTURE.md](../../docs/AGENT_ARCHITECTURE.md)。

## 一、核心工程铁律

1. **标准底座优先，绝不重复造轮子**：
   - 消息协议、对话模型基类、工具基类与 `InjectedToolArg` 统一复用已安装的 `langchain_core`（经 `Mojing.llm.messages` / `Mojing.llm.base` / `Mojing.tools.base` 导出），严禁手搓重复抽象或维护多套并存机制。
   - 主对话统一走 `turn_orchestrator.py` + `MojingSessionLoop`，不重新引入主对话 LangGraph。
2. **绝不伪造数据、绝不吞错、绝不打硬编码补丁**：
   - 上游服务（测肤/天气/护肤柜/模型/Redis）失败或缺失核心字段时必须显式报错或返回带原因的失败态，**严禁伪造默认数值（如虚构温度/湿度/空柜成功）或写空 `except: pass`**。
   - **严禁在业务代码或提示词里写死特定城市、经纬度坐标、评测题原句或特定回复字眼补丁**；**严禁在生产代码中检测 `unittest.mock`**。
3. **安全与权限由代码与数据库硬锁，不信任模型自述**：
   - `tenant_key`、`session_key`、`device_id`、`user_confirmed` 等敏感或审批参数必须声明为 `InjectedToolArg`（对模型物理隐藏并剥离伪造入参）。
   - 护肤柜删除/替换走 `backend.hitl_approvals` 服务端硬审批单（0-Token 原子落库）；所有 PG 只读查询走 `PostgresDatabase.acquire_readonly(tenant_key=...)` 引擎级只读事务。
   - 高频读低频写数据（`USER.md`、护肤柜列表/摘要）走 `Mojing/infra/user_read_cache.py` Redis Cache-Aside（先写 PG 再精准 `DEL` 失效，Redis 故障记录告警并降级回源 PG）。
   - 资格门禁、日配额阈值（8/20）与固定失败引导文案固化在代码常量里；写工具严格 Redis fail-closed 幂等与 `uncertain_after_timeout`（超时禁重试）。
4. **缓存前缀、异步卫生与脱敏**：
   - 稳定前缀不放时间戳或动态字段，`leak_canary` 只放动态尾部；严禁打印 `.env`、DSN、手机号、租户 UUID、session id 或签名 URL。
   - 外部 HTTP 请求必须设显式 `timeout` 与 `trust_env=False`；模型、PG、Redis 客户端在容器生命周期内复用；业务实例保持水平无状态，跨 Worker 共享信号走 PG/Redis（带 TTL）。
   - 严禁拿盲测集 `held_out_blind_cases.py` 调 Prompt（`eval/golden/` 只读与 `eval/regression/` Append-Only 由 CI 自动强锁）。

## 二、测试与反降标纪律

1. 优先写穿透真实逻辑（`ToolExecutionRuntime`、真实 PG 只读事务/Redis、真实 `OutboxDispatcher`）的边界与故障注入测试，拒绝全 `MagicMock` 假绿单测。
2. 严禁在 diff 中用 `pytest.mark.skip` / `# noqa` 压错、削弱断言或放宽阈值凑绿灯。
3. 注释只解释 **Why（为什么这么写与隐藏业务边界）**，保持简洁纯中文，不堆砌机械模板废话。
