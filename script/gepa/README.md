# SimpleClaw GEPA Harness

这套目录只做一件事：把 `SimpleClaw` 的真实 Agent 运行接到 GEPA 的 `optimize_anything`。

当前范围收窄在“新手期单轮主回复”，用一批从 `MD/测试样本.md` 转写而来的行为样本评估：

- 明确护肤愿望
- 低意图闲逛
- 拒绝或暂缓拍照
- 轻量护肤问答
- 闲聊、异常输入、边界安全

## 当前设计

- `cases/novice_flow_v2.yaml`
  - 定义 prompt 候选、样本、成功标准、行为检查和 `dfeedback/dpareto/regression/test` 拆分。
  - 不把标准回复喂给 GEPA；GEPA 只看到可迁移的行为标准和失败诊断。
- `contracts/novice_contracts.yaml`
  - 定义可复用的 behavior contracts 和 check library。
  - 样本可以只写 `contract + user_query + slots`，由 loader 展开成完整 eval case。
- `evaluation.py`
  - 用真实 `script.runner.runner.run_scenario_dict()` 跑 Agent。
  - 评分由两部分组成：
    - `hard_assertions`：工具、任务、长度、禁词等确定性检查
    - `behavior_checks`：自我介绍、陪伴感、不要高压推拍照等局部规则
  - 每条评估输出 `score + failed_checks + evidence + feedback_text + target_components`，用于 GEPA 反思。
- `overrides.py`
  - 只做内存级 prompt override，不改正式 prompt 文件。
- `run_baseline.py`
  - 用当前正式 prompt 跑 case 内全部样本，得到基线。
- `run_optimize.py`
  - 只把 `dfeedback` 样本作为 GEPA 的反思数据，把 `dpareto` 样本作为 Pareto candidate selection。
  - `regression/test` 样本不参与优化，只用于优化后人工验收和回归。

旧命名仍兼容：`train -> dfeedback`、`val -> dpareto`、`holdout -> regression`。

## 样本结构

一个 case 样本不是标准答案，而是行为评测规格：

- `user_query` / `media`：当前输入。
- `contract` / `slots`：可选，引用可复用行为契约，并用 slots 实例化目标、关键词等局部变量。
- `conversation_history`：可选，多轮场景的前置上下文描述；当前单轮 harness 会先把它作为 evaluator 反馈上下文保留。
- `runtime_state` / `available_tools`：可选，用于说明工具断言依赖的运行时背景。
- `expected_behavior`：自然语言目标，不应写成可复制的标准回复。
- `hard_assertions`：确定性运行检查，属于 runtime 反馈。
- `behavior_checks`：局部行为检查，可用 `check_type` 标注 `lexical / semantic / runtime`。
- `editable_components`：失败时允许 GEPA 优先改哪些 prompt 组件。

新格式推荐把长规则抽到 contract：

```yaml
contract_sources:
  - ../contracts/novice_contracts.yaml

examples:
  - id: goal_acne
    split: dfeedback
    contract: explicit_skin_goal_entry_v1
    user_query: "我想改善脸上的痘痘"
    slots:
      goal: 痘痘
      ack_terms: ["痘痘", "长痘", "脸上的痘"]
```

loader 会把它展开成：

- contract 的 `expected_behavior / rubric / editable_components`
- contract 引用的 `hard_assertion_library`
- contract 引用的 `check_library`
- slots 替换后的局部关键词和提示

旧的长样本格式仍然兼容，适合特殊样本或临时实验。

当前 scoring formula：

```text
total = (hard_weight * hard_score + behavior_weight * behavior_score) / (hard_weight + behavior_weight)
hard_score = passed_hard_assertions / total_hard_assertions
behavior_score = passed_behavior_weight / total_behavior_weight
```

`behavior_checks` 可以补充：

- `guidance`：为什么这个检查重要。
- `prompt_fix_hint`：失败后希望 prompt 往哪个规则方向修。
- `positive_example` / `negative_example`：短正反例，只用于帮助反思，不作为标准答案复制。

## 为什么写在 SimpleClaw 侧

这是 GEPA 的正常接法。

GEPA 是优化器，不知道 `SimpleClaw` 如何拼 prompt、如何跑工具、如何注入 provider。
所以正确做法不是改 GEPA 源码，而是在业务侧写 evaluator，把：

- 候选 prompt
- 真实运行
- 成功标准
- 反馈信息

接给 `optimize_anything`。

## 运行方式

先跑当前基线：

```bash
cd /Users/raofenghao/Documents/develop/Agent/SimpleClaw
python -m script.gepa.run_baseline --case script/gepa/cases/novice_flow_v2.yaml
```

跑新手期回归集：

```bash
cd /Users/raofenghao/Documents/develop/Agent/SimpleClaw

# 查看可用回归套件
python -m script.gepa.run_regression --list

# 快速短场景回归：scenario1-6
python -m script.gepa.run_regression --suite novice_fast_regression

# 长旅程回归：完整新手期旅程 + 情绪到首次日记
python -m script.gepa.run_regression --suite novice_journey_regression

# 完整新手期回归：短场景 + 长旅程
python -m script.gepa.run_regression --suite novice_all_regression
```

当前分层：

- `novice_fast_regression`：短场景，适合每次 prompt 小改后快速确认局部行为没有退化。
- `novice_journey_regression`：长旅程，适合检查多个局部能力串起来后是否仍自然，不重复催拍、不工具神圣化、不忘上下文。
- `novice_all_regression`：接受 GEPA 候选或较大 prompt 改动前后的完整验收。

只做结构检查，不真正调用 GEPA：

```bash
cd /Users/raofenghao/Documents/develop/Agent/SimpleClaw
python -m script.gepa.run_optimize \
  --case script/gepa/cases/novice_flow_v2.yaml \
  --dry-run
```

正式跑 GEPA：

```bash
cd /Users/raofenghao/Documents/develop/Agent/SimpleClaw
python -m script.gepa.run_optimize \
  --case script/gepa/cases/novice_flow_v2.yaml \
  --reflection-provider kimi \
  --module-selector round_robin \
  --reflection-minibatch-size 3 \
  --max-metric-calls 80 \
  --max-candidate-proposals 16
```

推荐直接用环境变量配置 Kimi。只要存在 `KIMI_API_KEY`，脚本默认会按 Kimi 处理 reflection model：

```bash
export GEPA_REFLECTION_PROVIDER=kimi
export KIMI_API_KEY="你的 key"
export KIMI_API_BASE="https://api.moonshot.cn/v1"
export KIMI_MODEL="kimi-k2.5"
export GEPA_REFLECTION_TIMEOUT_S="90"
python -m script.gepa.run_optimize --case script/gepa/cases/novice_flow_v2.yaml
```

如果你想手动覆盖默认模型，也可以显式传：

```bash
python -m script.gepa.run_optimize \
  --case script/gepa/cases/novice_flow_v2.yaml \
  --reflection-provider kimi \
  --reflection-model kimi-k2.5
```

如果你不是用 Kimi，而是别的 OpenAI-compatible provider，可以把额外参数用 JSON 传进去：

```bash
export GEPA_REFLECTION_LM_KWARGS_JSON='{"api_base":"https://your-base/v1","api_key":"your-key"}'
```

## 输出约束

- 正式 prompt 文件不会被自动覆盖。
- 每次 run 的候选 prompt 会写到：
  - `script/gepa/runs/<run_id>/seed_candidate/`
  - `script/gepa/runs/<run_id>/best_candidate/`
- 审查通过后，再人工决定是否替换正式 prompt。

## 当前边界

这版先不处理：

- provider 注入优化
- cold path / postprocess / memory compressor
- 多轮闭环
- 图片分析真实链路

先把第一轮文本入口打磨稳，再继续往后加样本。
