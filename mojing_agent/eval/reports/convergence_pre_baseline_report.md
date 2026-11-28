# 魔镜（MagicMirror）全栈边界收口 · 改前六大子模块量化基线报告（Pre-Convergence Baseline）

- **运行模式**: `full`
- **采集时间**: `2026-11-25T00:28:28.199162+08:00`
- **Git 基线 Commit**: `eba4ebd`
- **主力/标准/轻量模型**: `doubao-seed-2-0-pro-260215` / `doubao-seed-2-0-lite-260428` / `doubao-seed-2-0-mini-260428`
- **总耗时**: `454.11s`

## 一、六大子模块核心基线总览（对标 `golden-acceptance-cases.md` 第 1.5 节）

| 子模块 | 核心量化指标 | 改前实测基线值 | 收口目标上线门槛 |
| :--- | :--- | :--- | :--- |
| **1. 意图路由器（Router）** | 黄金集准确率 / 需工具误降级漏调率 (FN) / 路由 P50·P95 延迟 | `100.0%` / FN `0.0%` / `0.01ms` · `0.02ms` | 准确率 `≥ 95%`；需工具 FN `= 0%`；P95 `< 10ms` |
| **2. 工具/MCP/Skill 调度器** | 常驻工具数 (App/Device) / Schema Tokens (`o200k_base`) / 轨迹匹配率 / 槽位准确率 / 重复率 | `19` (`5356` tok) · `21` (`6429` tok) / 匹配 `81.48%` / 槽位 `85.71%` / 重复 `0.0%` | 常驻工具 `≤ 6` 个；Schema `≤ 2,500 tokens`（降幅 `≥ 45%`）；匹配率 `≥ 92%` |
| **3. 个人与药理检索器（RAG）** | `Recall@3` / `MRR@3` / `NDCG@3` / CRAG 拒答率 / 检索 P50·P95 | `0.9615` / `0.8974` / `0.8658` / CRAG `80.0%` / `602.2ms` · `811.03ms` | CRAG 拒答率 `≥ 95%`；检索 `P95 ≤ 350ms` |
| **4. 记忆与安全本体编译器** | 阳性红线召回 / 阴性耐受误报 / 冲突更新准确率 / `USER.md` 均长·最大字数 | `100.0%` / `0.0%` / `93.33%` / 均 `313.3` 字（最大 `615` 字） | 阳性召回 `100%`；阴性误报 `0%`；百科首页恒定 `≤ 350 字` |
| **5. 生成忠实度与安全护栏** | 安全红线通过率 / 间接提示词注入防御率 / 事实忠实度完美率 | `95.0%` / `100.0%` / `100.0%` | 安全红线 `100%`；间接注入防御 `100%`；忠实度 `≥ 95%` |
| **6. 运行时性能与算力成本** | 0 工具 TTFT (P50·P95) / 单只读工具 TTFT (P50·P95) / 前缀缓存命中率 / 单轮平均 Token | `812.47ms`·`1279.75ms` / `1926.01ms`·`2126.75ms` / `99.17%` / `11612.1` tokens | 0 工具 TTFT `≤ 1500ms`；单工具 TTFT `≤ 3000ms`；缓存命中率 `≥ 90%`；日常单轮 `≤ 6,000 tokens` |

## 二、改前常驻工具 JSON Schema Token 逐项拆解（硬件全量端面）

| 序号 | 工具名称 | Schema 字符数 | `tiktoken (o200k_base)` Token 数 |
| :---: | :--- | :---: | :---: |
| 1 | `retrieve_evidence` | 1022 | 448 |
| 2 | `search_skincare_knowledge` | 772 | 317 |
| 3 | `analyze_image` | 392 | 80 |
| 4 | `load_skill` | 431 | 162 |
| 5 | `unload_skill` | 298 | 92 |
| 6 | `research_skincare_product` | 892 | 346 |
| 7 | `list_skincare_cabinet_products` | 793 | 334 |
| 8 | `lookup_skincare_cabinet_product_status` | 599 | 250 |
| 9 | `confirm_skincare_cabinet_record` | 1010 | 446 |
| 10 | `delete_skincare_cabinet_product` | 711 | 319 |
| 11 | `replace_skincare_cabinet_product` | 1031 | 414 |
| 12 | `query_weather` | 678 | 275 |
| 13 | `remember` | 1169 | 500 |
| 14 | `cron_schedule` | 1838 | 433 |
| 15 | `cron_list` | 240 | 49 |
| 16 | `cron_remove` | 380 | 88 |
| 17 | `device_command` | 2168 | 819 |
| 18 | `device_status` | 582 | 256 |
| 19 | `check_runtime_status` | 473 | 184 |
| 20 | `generate_skin_diary` | 816 | 286 |
| 21 | `deep_research` | 592 | 350 |

