# ADR-0009: 生产级 AgentOps 质量闭环——增量回归集、无副作用沙箱重放/影子对比、隐式负反馈与二元 CoT 裁判校准

- **Status**: Accepted
- **Date**: 2026-11-28

## Context

对照工业界生产级 AI Agent 生命周期质量保障标准（Pre-launch 门禁 -> Rollout 灰度/影子验证 -> Production Loop 线上闭环），审计发现现有体系已完成约 70% 底座（`eval/golden/*.py` 375 条冻结用例、387 条 `pytest`、Langfuse Trace 导出、跨轮显式纠错回链、运行时步数/Token/HITL/Canary 护栏与 `ab_experiment.py` 分桶），但存在 4 处闭环断点：

1. **黄金集只读冻结与线上 Bad Case 回流断层**：
   - `eval/golden/*.py` 为防篡改设为 100% 只读，但缺少独立的**只增不改（Append-Only）线上回归集**，导致真实线上修复过的典型缺陷（如纯发正脸照 `message=""` 误许诺生成肌肤日记、无图鉴品漏品类、带历史自拍时鉴品串图等）无法沉淀进 `eval/run_convergence_eval.py` 发布门禁。
2. **缺少零副作用沙箱重放（Replay）与对话主链路影子对比（Shadow Mode）**：
   - 拿到线上异常 `trace_id` 或迭代新版 Prompt/模型时，缺少物理屏蔽写工具副作用（只读工具真跑、写/异步提交工具拦截 Mock）的一键重放与新旧双跑对比器。
3. **隐式负反馈与 A/B 业务代理指标（Proxy Metrics）不全**：
   - 仅捕获了显式纠错词（“不对/说错了”），未捕获**相邻轮语义重复表述意图（Query Reformulation）**；A/B 分桶缺少按桶聚合的**多轮重述率、中途打断放弃率（`cancelled`）与显式点踩（Thumbs Down）回链**。
4. **在线抽样裁判断链与量表颗粒度过粗**：
   - 将在线 Judge 移出对话热路径后，缺少独立进程外的 `5%~10%` 定时/批式抽样二元 CoT 裁判（`evidence + reasoning + root_cause_category + PASS/FAIL`）及基于人工盲评真值集的 Cohen's Kappa（$\ge 0.80$）自动校准门禁。

## Decision

1. **双轨黄金资产制（冻结基线只读 + 增量回归集 Append-Only）**：
   - `eval/golden/*.py` 继续保持 **100% 物理只读**；
   - 新建 `eval/regression/production_bad_cases.jsonl` 作为线上脱敏 Bad Case 增量回归集，通过 Git 历史守卫强制 **Append-Only（严禁删除或弱化既有 `case_id`）**，接入唯一总控 `eval/run_convergence_eval.py --module regression`，并在 `eval/release_gate.py` 强制要求线上回归集通过率 $= 100\%$、工具参数幻觉率 $= 0\%$、安全拦截率 $= 100\%$、核心完成率 $\ge 90\%$。
2. **零热路径抽税的隐式信号与 A/B 代理指标**：
   - 对话热路径仅执行纯内存 $O(1)$ 计算：基于 `zh_tokenizer` 分词与字符 Bigram Jaccard 识别相邻轮用户重述追问（`user_reformulated_next_turn`），连同 `user_corrected_next_turn`、`turn_abandoned`（流式打断取消）与 `thumbs_down` 按 A/B 实验桶聚合统计并回写 Langfuse Trace Score。
3. **二元 CoT 裁判、4 类标准根因与双盲 Kappa 校准**：
   - 在 `eval/rubrics.py` 提供二元 CoT 裁判（强制先输出 `evidence` 与 `reasoning`，归因至 `context_failure | tool_interface_failure | reasoning_failure | model_capability | none`，再输出 `PASS | FAIL` 与 `safety_pass`）；
   - 建立 `eval/calibration/judge_human_gold.jsonl` 人工盲评真值集与 `eval/calibrate_judge.py`，强制校准一致性系数 Cohen's Kappa $\ge 0.80$；
   - 建立独立进程外抽样飞轮 `eval/run_offline_sample_flywheel.py`，零阻塞抽取 `5%~10%` 线上常例 + `100%` 隐式/护栏异常 Trace 跑裁判并导出候选回归项。
4. **物理写隔离沙箱重放与影子对比（`eval/replay_and_shadow.py`）**：
   - 实现 `SideEffectFreeToolWrapper`：凡 `read_only=False` 或 `execution_mode="durable"` 的写工具在重放/影子模式下 100% 物理拦截落库与外部副作用，仅记录调用轨迹并返回确定性沙箱回执；支持单 `trace_id`/快照重放与 `control vs candidate` 影子双跑对比。

## Consequences

- **收益**：不增加线上对话 `1ms` 额外 LLM 延迟，彻底打通「线上信号捕获 -> 进程外抽样二元裁判 -> 4 类根因归因 -> 沙箱无损重放 -> Append-Only 黄金回归集 -> 发布硬门禁」完整闭环。
- **不变量**：`eval/golden/*.py`、`eval/reports/` 封存报告、SQL 迁移文件、CI 配置及主 Agent 常驻 6 核心工具 Schema 保持 100% 不变。
