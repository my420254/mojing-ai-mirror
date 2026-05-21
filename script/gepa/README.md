# SimpleClaw GEPA Harness

这套目录只做一件事：把 `SimpleClaw` 的真实 Agent 运行接到 GEPA 的 `optimize_anything`。

当前范围故意收窄，只保留新手期的两个单轮样本：

1. `你好呀`
2. `最近感觉有点爆痘痘了`

## 当前设计

- `cases/novice_day1.yaml`
  - 定义 prompt 候选、样本、成功标准、行为检查。
- `evaluation.py`
  - 用真实 `script.runner.runner.run_scenario_dict()` 跑 Agent。
  - 评分由两部分组成：
    - `hard_assertions`：工具、任务、长度、禁词等确定性检查
    - `behavior_checks`：自我介绍、陪伴感、不要高压推拍照等局部规则
- `overrides.py`
  - 只做内存级 prompt override，不改正式 prompt 文件。
- `run_baseline.py`
  - 用当前正式 prompt 跑这两个样本，得到基线。
- `run_optimize.py`
  - 把这两个样本作为 GEPA 的 dataset，输出候选到 run 目录。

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
python -m script.gepa.run_baseline --case script/gepa/cases/novice_day1.yaml
```

只做结构检查，不真正调用 GEPA：

```bash
cd /Users/raofenghao/Documents/develop/Agent/SimpleClaw
python -m script.gepa.run_optimize \
  --case script/gepa/cases/novice_day1.yaml \
  --dry-run
```

正式跑 GEPA：

```bash
cd /Users/raofenghao/Documents/develop/Agent/SimpleClaw
python -m script.gepa.run_optimize \
  --case script/gepa/cases/novice_day1.yaml \
  --reflection-provider kimi \
  --module-selector all \
  --max-metric-calls 40 \
  --max-candidate-proposals 12
```

推荐直接用环境变量配置 Kimi。只要存在 `KIMI_API_KEY`，脚本默认会按 Kimi 处理 reflection model：

```bash
export GEPA_REFLECTION_PROVIDER=kimi
export KIMI_API_KEY="你的 key"
export KIMI_API_BASE="https://api.moonshot.cn/v1"
export KIMI_MODEL="kimi-k2.5"
export GEPA_REFLECTION_TIMEOUT_S="90"
python -m script.gepa.run_optimize --case script/gepa/cases/novice_day1.yaml
```

如果你想手动覆盖默认模型，也可以显式传：

```bash
python -m script.gepa.run_optimize \
  --case script/gepa/cases/novice_day1.yaml \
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
