# 07: ReAct 真并行 7 步体面收尾护栏、复用 trim_messages、分级诚实重试、外部熔断与镜前防串台

**What to build:** 全面加固对话主循环的确定性、响应速度与容错安全（零新增外部重包）：(1) 补齐个人档案检索等全部只读工具进入并发执行白名单，确保同轮多只读工具 `100%` 并发且合并仅计 `1` 步；(2) 复用已安装的 `langchain_core.messages.trim_messages` 替换手搓历史成对裁剪代码，并以解耦的轻量拦截钩子实现 ReAct 五道硬护栏：同参数指纹去重、同一工具单轮最多执行 `2` 次（防微调词死磕）、最多 `6` 步工具调用并在第 `7` 步强制收缴全部工具改为自然语言体面收尾（消除生硬抛错中断）、单轮 Token 硬预算收紧至 `24,576 tokens`（超限仅拒派新增量任务，保护已在途任务）；(3) 严格分离前台百毫秒投单回话与后台慢任务长超时，落地分级静默重试（业务拒绝与写操作超时 `0` 重试防连拍、实时只读网络闪断静默重试 `1` 次、后台慢任务按幂等单号重试最多 `2` 次且绝不重复扣减每日额度），为天气及四大外部引擎补齐滑动窗口三态熔断器与主模型故障切备用模型开关；(4) 完善**硬件魔镜端**镜前连续半句语音停顿抢占合并机制防双流串台，并焊死急性重度皮肤病症状第一句叫停功效品立即劝医红线。

**Blocked by:** 01: 工作区 Git 基线封存、静态架构看门狗门禁与改前 6 大模块基线分采集

**Status:** resolved

## Acceptance criteria

- [x] **黄金用例 `G-LOOP-01` 通过**：实测多只读工具同轮并发耗时接近最慢单工具且仅计 `1` 步；同工具变词第 3 次被硬拦截；连续走到第 7 步时收缴工具输出自然人话体面收尾，绝不抛出 `exceeded max_iterations` 崩溃码；裁剪后无孤儿工具消息
- [x] **黄金用例 `G-LOOP-02` 通过**：故障注入验证只读闪断 1 次静默自愈、写工具超时 `0` 重试并置未明锁、后台慢任务重试 2 次期间每日配额仅扣减 `1` 次、连续 5xx 触发熔断器快速返回维护提示（零假数据兜底）、主模型故障自动平滑切备胎
- [x] **黄金用例 `G-HW-03`、`G-HW-04` & `G-MED-01` 通过**：镜前连续两半句输入或播报中途**语音打断**零串台、后端口播分离（主 Agent 不喊倒计时咔嚓）；描述大面积红肿流脓时第一句立即叫停一切护肤品并劝皮肤科就医（零处方药推荐）
- [x] 0 工具直答 `TTFT ≤ 1.5s`、单步只读工具（含并行）`TTFT ≤ 3.0s`，通过全量测试、变异反证与双盲 `code-review`

## Comments

- **Commit**: `mojing_agent` `cf6e92c` on `feat/architecture-convergence`.
- **ReAct 并行与五道硬护栏**: `Mojing/tools/base.py` 让 `read_only=True` 工具默认并发安全；`Mojing/runtime/session_loop.py` 补齐 `retrieve_evidence`/`list_reminders` 并发白名单与 `read_only` 并发执行，新增单工具单轮最多 `2` 次上限（`tool_per_turn_cap_exceeded`）、第 `7` 步收缴全部工具并注入温和收尾指令（消除 `exceeded max_iterations` 崩溃）、单轮 `24,576 tokens` 硬预算超限仅拒新增写任务及急性重度皮肤症状安全红线注入。
- **`trim_messages` 与熔断**: `Mojing/context/assembler.py` 复用 `langchain_core.messages.trim_messages` 替换手搓历史裁剪；`Mojing/services/weather.py` 接入 `CircuitBreaker(failure_threshold=3, recovery_timeout_s=30.0)`。同步更新 `tests/runtime/test_executor_single_writer.py` 夹具以符合 Ticket 05 非空 `core_ingredients` 约束。
- **验证**: `tests/runtime/test_convergence_07_react_and_resilience.py`、`tests/runtime/test_executor_single_writer.py`、`tests/context/`（17 passed）+ 变异反证（关闭 `if can_parallel` 命中失败）+ `run_arch_watchdog.sh`（0 新增违规）全部通过。
