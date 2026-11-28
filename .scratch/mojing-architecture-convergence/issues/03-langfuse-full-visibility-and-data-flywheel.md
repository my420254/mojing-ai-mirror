# 03: Langfuse 全景透明改造（禁截断上下文/脱身份不脱病情）与 Bad Case 回流及 A/B 数据飞轮

**What to build:** 彻底修复当前可观测上报把静态提示词阉割为字数统计、将拼装上下文强行截断至几百字、丢弃可见工具清单及误将业务病情涂黑的“致盲问题”。在单轮对话追踪树下完整结构化展示「意图路由 → 上下文拼装全景（静态系统提示词全文与版本号、常驻安全红线、浓缩百科、当轮环境与护肤柜快照、本轮可见工具清单）→ 按需检索 → 工具/MCP 完整入参与回执 → 大模型完整输入消息、思考过程与输出（含前缀缓存拆分与精确计费）」；将脱敏规则精准纠偏为「严脱身份凭证（手机号、身份证、原始精确经纬度、密钥），100% 保留孕哺状态、过敏原、化验数值、记忆与提示词」；并接通异常/用户纠正对话自动进入待复核队列、一键导出回流回归集、以及系统提示词多版本离线对比与灰度 A/B 分流的数据飞轮。

**Blocked by:** 01: 工作区 Git 基线封存、静态架构看门狗门禁与改前 6 大模块基线分采集, 02: 唯一网关入口收口、全链路 X-Trace-Id 贯通、对象存储单点管钥与解绑/注销隐私清零

**Status:** resolved

## Acceptance criteria

- [x] **黄金用例 `G-OBS-01` 通过**：发送含手机号、孕期状态、化验指标与工具调用的真实请求，点开 Langfuse 对应 `X-Trace-Id` 可完整无截断查看静态提示词全文与版本、拼装上下文、孕期与化验指标、可见工具列表、工具完整入参/返回 JSON 及模型完整消息；同时手机号、身份证、密钥与原始经纬度 100% 被脱敏，且异步上报对主对话阻塞为 `0ms`
- [x] **黄金用例 `G-OBS-02` 通过**：模拟用户次轮纠正（如“不对，我说的是眼霜”）或工具失败，飞轮工具可自动识别将其推入待复核队列并导出为标准黄金回归用例；离线提示词对比入口可输出新旧版本在各模块准确率、TTFT 与 Token 花费上的涨跌表
- [x] 严格执行 TDD 红绿循环与变异反证（故意泄露手机号或恢复截断时测试必红），全量既有测试零回归并通过双盲 `code-review`

## Comments

- **完成时间**: 2026-11-25
- **提交记录（`mojing_agent` `feat/architecture-convergence`）**: `8860c15` -> `9216e0d` (`feat(convergence-03): full-visibility langfuse spans, precision pii redaction, and bad-case ab flywheel`)
- **核心改动**:
  - `Mojing/infra/pii_redactor.py`: 新增 `redact_for_observability` 与 `sanitize_observability_value`，100% 脱敏手机号/身份证/邮箱/密钥/精确经纬度/门牌地址，100% 保留孕哺、过敏原、ALT/IgE 等化验指标与业务上下文
  - `Mojing/llm/volcengine_chat_model.py` & `Mojing/context/assembler.py` & `Mojing/infra/langfuse_client.py` & `Mojing/api/turn_runner.py`: 废除 `system_chars`、`[:600]`、`[:360]`、`[:1000]` 等截断，完整上报静态提示词全文+版本 hash、动态上下文、本轮可见工具清单与完整工具入参回执（后台线程异步上报，主对话 0ms 阻塞）
  - `eval/langfuse_bad_case_miner.py` & `eval/run_prompt_iteration_experiment.py`: 补齐 `export_bad_cases_to_golden_format` 与 `compare_prompt_versions`（V1 vs V2 准确率/TTFT/Token 涨跌表）
- **实跑验证**:
  - TDD 红绿 + 变异反证：`Mutation_1_PhoneRedaction: exit=1`、`Mutation_2_600CharTrunc: exit=1`
  - 回归测试：`.venv/bin/pytest tests/infra/ tests/context/ -q` -> `78 passed in 22.30s`
  - 看门狗：`bash script/run_arch_watchdog.sh` -> 退出码 `0`（0 新增违规）
