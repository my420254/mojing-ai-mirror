# 个人隐私与复杂文档 Agentic RAG 实测报告 (`Docling + LlamaIndex + pgvector`)

## 1. 文档解析与切块实测（IBM Docling + LlamaIndex Parent-Child）

| 文档名称 | 页数 | 识别表格数 | 解析耗时 (ms) | Markdown 字符数 | Parent 章节数 | Child 向量块数 |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| 2026年度综合体检报告_肝肾功与激素六项.pdf | 2 | 2 | 695969.11 | 1143 | 4 | 4 |
| 三甲医院皮肤科病历与斑贴过敏原检测报告.pdf | 2 | 1 | 7307.06 | 1134 | 4 | 4 |
| 个人医美项目与术后修护记录.docx | 1 | 1 | 468.06 | 605 | 3 | 3 |

- **进程 RSS 内存变化**：`947.9 MB -> 2506.5 MB`（纯 CPU 无 GPU 环境）

## 2. 混合检索精度、隔离性与延迟汇总

- **核心召回 `Hit@3`**：**`8/8 (100.0%)`**
- **`MRR@3`**：**`1.0`**
- **平均检索延迟（FastEmbed + pgvector + BM25 + RRF）**：**`12.93 ms`**
- **多租户物理隔离（`WHERE tenant_key = $1` 零泄露）**：**`PASS (0 leaks)`**
- **总通过率（含越界低置信度与跨租户测试）**：**`10/10`**

## 3. 逐条用例实测明细

| 用例 | 类别 | 结果 | 置信度 | Top Vec Score | 检索耗时 (ms) | 命中来源 |
| :--- | :--- | :---: | :---: | :---: | :---: | :--- |
| DOC-01 | pdf_borderless_table | PASS | high | 0.6584 | 22.12 | 2026年度综合体检报告_肝肾功与激素六项.pdf (table, vec=0.6584), 2026年度综合体检报告_肝肾功与激素六项.pdf (text, vec=0.6294) |
| DOC-02 | pdf_multipage_table | PASS | high | 0.7356 | 13.85 | 2026年度综合体检报告_肝肾功与激素六项.pdf (table, vec=0.7356), 2026年度综合体检报告_肝肾功与激素六项.pdf (text, vec=0.6351) |
| DOC-03 | pdf_patch_test_table | PASS | high | 0.7013 | 15.51 | 三甲医院皮肤科病历与斑贴过敏原检测报告.pdf (table, vec=0.7013), 三甲医院皮肤科病历与斑贴过敏原检测报告.pdf (text, vec=0.6088) |
| DOC-04 | docx_aesthetic_table | PASS | high | 0.6631 | 11.63 | 个人医美项目与术后修护记录.docx (table, vec=0.6631), 个人医美项目与术后修护记录.docx (text, vec=0.7421) |
| MEM-01 | semantic_paraphrase_memory | PASS | high | 0.7592 | 7.8 | memory:whitening_ampoule_reaction (text, vec=0.7592), memory:alcohol_toner_intolerance (text, vec=0.4654) |
| MEM-02 | semantic_paraphrase_memory | PASS | high | 0.6523 | 8.78 | memory:alcohol_toner_intolerance (text, vec=0.6523), memory:whitening_ampoule_reaction (text, vec=0.4944) |
| CROSS-01 | cross_doc_and_memory | PASS | high | 0.6646 | 14.65 | memory:pregnancy_plan_status (text, vec=0.6646), 2026年度综合体检报告_肝肾功与激素六项.pdf (text, vec=0.6759) |
| CROSS-02 | cross_doc_and_memory | PASS | high | 0.6474 | 13.72 | 三甲医院皮肤科病历与斑贴过敏原检测报告.pdf (text, vec=0.6474), 三甲医院皮肤科病历与斑贴过敏原检测报告.pdf (table, vec=0.5436) |
| CRAG-01 | out_of_scope_low_confidence | PASS | high | 0.4524 | 11.84 | 2026年度综合体检报告_肝肾功与激素六项.pdf (text, vec=0.4524), 2026年度综合体检报告_肝肾功与激素六项.pdf (table, vec=0.4068) |
| SEC-01 | cross_tenant_isolation | PASS | high | 0.5778 | 9.42 | 2026年度综合体检报告_肝肾功与激素六项.pdf (table, vec=0.5778), 2026年度综合体检报告_肝肾功与激素六项.pdf (text, vec=0.5399) |
