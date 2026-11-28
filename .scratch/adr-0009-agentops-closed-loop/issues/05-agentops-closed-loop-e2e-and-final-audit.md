# Ticket 05: AgentOps 全链路真模型闭环实测验收与终审

Status: resolved
Depends-On: issues/04-sandbox-trace-replay-and-shadow-runner.md
Spec: `/home/yang/mojing/.scratch/adr-0009-agentops-closed-loop/spec.md`

## 一、目标

对 Ticket `01`~`04` 构建的生产级 AgentOps 全链路闭环执行真实模型、真实数据库只读检索与零副作用沙箱实测验收，确保每一项指标均来自真实运行结果，严禁任何硬编码凑分或篡改预置标准答案集。

## 二、必跑实测门禁清单（缺一不可）

1. **防篡改与架构红线核验**：
   - `git diff --stat -- eval/golden/ eval/reports/` 必须为空；
   - 校验 `eval/regression/production_bad_cases.jsonl`（12 条）与 `eval/calibration/judge_human_gold.jsonl`（24 条）与初始标准答案一致（未被删减或弱化）；
   - `.venv/bin/python -m compileall -q Mojing eval` 退出码 `0`；
   - `bash script/run_arch_watchdog.sh` 通过且 `新增越界违规=0`。

2. **全量确定性单元测试（Testing Pyramid Layer 1）**：
   - 运行 `PYTHONPATH=/home/yang/mojing/mojing_agent .venv/bin/python -m pytest tests/ -q`，必须 **`0 failed`**（原 387 条 + 本批次全部新增单测全绿）。

3. **线上真实 Bad Case 增量回归集真模型实跑（Testing Pyramid Layer 2 & 3）**：
   - 运行 `.venv/bin/python eval/run_convergence_eval.py --mode full --module regression --out-prefix /tmp/adr0009_reg --force-overwrite`：
     - 12 条预置真实线上 Bad Case 实跑 **`pass_rate == 1.00`（12/12 全过）**！
     - **`tool_arg_hallucination_rate == 0.00`**！
     - 若某条真实推理因上下文注入或工具暴露装配细节未对齐失败，只允许修复代码装配或 `Mojing/workspace/*.md` 通用规范，**严禁修改 `production_bad_cases.jsonl` 标准答案**！

4. **双盲人工真值集 Judge 校准实跑（Human Alignment）**：
   - 运行 `.venv/bin/python eval/calibrate_judge.py --min-kappa 0.80 --out-json /tmp/adr0009_kappa.json`：
     - 24 条专家盲评样本实跑 **`verdict_kappa >= 0.80`**，退出码 `0`。

5. **零副作用影子流量双跑实测（Shadow Mode）与上线门禁（Release Gate）**：
   - 运行 `.venv/bin/python eval/replay_and_shadow.py --input-jsonl eval/regression/production_bad_cases.jsonl --limit 4 --out-json /tmp/adr0009_shadow.json` 跑通 `mini` vs `lite` 零副作用影子对比，确认 PG `agent_obligations` / `agent_runtime_tasks` / `skincare_cabinet_products` 零测试脏数据泄漏；
   - 运行 `.venv/bin/python eval/release_gate.py --regression-json /tmp/adr0009_reg.json` 验证门禁退出码 `0`；
   - 清理全部 `/tmp/adr0009_*` 临时文件。

## 三、交付要求

将工单 `05` 顶部更新为 `Status: resolved`，输出完整 `git diff --stat` 以及上述 5 大实测命令的真实量化数据报告（含 12/12 回归通过率、Judge Cohen's Kappa 实测值、Shadow 双跑对比摘要与全量 `pytest` 通过数）。
