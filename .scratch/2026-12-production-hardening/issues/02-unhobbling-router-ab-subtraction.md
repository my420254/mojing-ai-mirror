# 工单 02：强模型 Unhobbling——撤除非安全/非配额硬路由并做 20 轮 A/B 实测对照

- **Blocked by**: None
- **参考标准与原文**：
  - `/home/yang/ai-engineering-playbook/01-frontier-trends-2026-sep-dec.md`
  - `/home/yang/ai-engineering-playbook/references/vercel/we-removed-80-percent-of-our-agents-tools.md`
  - `/home/yang/ai-engineering-playbook/references/anthropic/2026_nov__latency_optimization__latency_optimization.md`

## 1. 现状缺陷
- `mojing_agent/Mojing/agent/` 中部分历史遗留的硬编码意图分流/抢答逻辑（为旧弱模型打的拐杖）会在多轮对话中截断或绕过完整上下文，导致记忆衔接错乱、答非所问。
- **严禁触碰的确定性护栏**：安全本体注入、医疗红线流式护栏、每日配额 429 门禁、0-Token HITL 确认锁、城市未提及防猜护栏、单工具/总步数上限熔断必须 100% 保留。

## 2. 改动范围
- 审计 `mojing_agent/Mojing/agent/turn_orchestrator.py` 及相关意图路由模块，列出所有非安全/非配额的硬编码意图分流与短路抢答逻辑；
- 在独立对照脚本中构造 **20 轮真实多轮上下文对话**（含跨轮指代“那瓶精华呢”、中途切换话题再切回、追问前文测肤细节、叠加过敏红线），在当前 live `:8003` 上做 **A（保留硬路由）vs B（撤除冗余硬路由，强模型直通+安全本体）** 实测，记录：
  - 上下文衔接正确率、工具调用准确率、P50/P95 TTFT、单轮平均 Token；
- 当 B 组质量持平或更优且 TTFT 满足红线（纯对话 P95 ≤ 1.5s，单工具 ≤ 3.0s）时，**彻底删除冗余硬路由代码与死分支**（零历史包袱，不留开关壳）。

## 3. 退出条件与验证命令
1. 输出改前 vs 改后 20 轮 A/B 量化对比表并记录在提交信息或评测报告中；
2. 全量单测与真实行为评测全绿：`cd /home/yang/mojing/mojing_agent && .venv/bin/pytest -q && .venv/bin/python eval/live_behavioral_eval.py`（10/10 PASS）；
3. **Mutation Check**：确认保留的安全/配额/城市护栏被人为破坏时对应属性测试 100% 报错（KILLED），随后还原。
4. 绿灯提交 `git commit`。
