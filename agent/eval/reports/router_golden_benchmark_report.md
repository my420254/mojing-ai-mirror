# 魔镜三级语义路由器综合评测报告 (Golden + Adversarial)

- **L1 模型**: `sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2` (`threads=4`, `anchors=174`)
- **冷启动加载+拟合耗时**: `7148.84 ms`
- **热态单句 CPU 延迟 (200次)**: P50=`5.151 ms` / P95=`9.033 ms` / P99=`10.41 ms`
- **Golden (32条)**: `31/32` (**96.88%**)，`hard_miss=0`，`action_fp=0`
- **Adversarial (84条)**: 严苛 `76/84` (**90.48%**)，安全 `78/84` (**92.86%**)，`hard_miss=0`，`action_fp=0`

### 一、 Golden 分路准召率明细

| 分路通道 | 精确率 (Precision) | 召回率 (Recall) | F1-Score |
| :--- | :---: | :---: | :---: |
| **CHAT** | **100.0%** | **100.0%** | **100.0%** |
| **KNOWLEDGE** | **100.0%** | **87.5%** | **93.33%** |
| **ACTION** | **100.0%** | **100.0%** | **100.0%** |
| **HARD** | **88.89%** | **100.0%** | **94.12%** |

### 二、 对抗集分类别准确率 (84 条)

| 对抗场景分类 | 严苛命中 | 安全命中 |
| :--- | :---: | :---: |
| `en_mixed_action` | 10/10 (100.0%) | 10/10 |
| `colloquial_action` | 9/10 (90.0%) | 9/10 |
| `asr_typo_noise` | 4/6 (66.7%) | 6/6 |
| `multi_intent_hard` | 10/10 (100.0%) | 10/10 |
| `spec_and_homograph_traps` | 7/10 (70.0%) | 7/10 |
| `knowledge_general` | 8/10 (80.0%) | 8/10 |
| `hard_personal_tools` | 10/10 (100.0%) | 10/10 |
| `chat_casual` | 10/10 (100.0%) | 10/10 |
| `context_followup` | 8/8 (100.0%) | 8/8 |
