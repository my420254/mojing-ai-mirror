# Mojing RAG 复杂文档解析与检索消融评测报告

- **语料规模**：真实解析 `.md / .docx / .pdf` 分块 + 混淆难例共 `15` 条（Embedding 批量建库耗时 `792.25ms`，硅基流动云端 `bge-m3`）

## 1. 复杂文件解析（Docling + Parent-Child 分块）

| 格式 | 文件 | 解析耗时(ms) | Markdown长度 | 表格完整保留 | 分块数(size=360) |
|---|---|---|---|---|---|
| MD | `skincare_formulation_matrix.md` | 2.74 | 704 | ✅ | 4 |
| DOCX | `barrier_repair_protocol.docx` | 4769.17 | 905 | ✅ | 2 |
| PDF | `sunscreen_uv_guide.pdf` | 11303.84 | 754 | ✅ | 1 |

## 2. 分段参数对比（`skincare_formulation_matrix.md`）

| `child_chunk_size` | `overlap` | 总分块数 | 含完整表格分块数 |
|---|---|---|---|
| 180 | 24 | 10 | 5 |
| 360 | 48 | 4 | 1 |
| 640 | 80 | 4 | 1 |

## 3. 检索策略消融实验（含硬混淆难例，K=3）

| 策略 | Recall@3 | MRR@3 | NDCG@3 | 单次平均耗时(ms) |
|---|---|---|---|---|
| `BM25_Only` | 0.500 | 0.500 | 0.546 | 509.42 |
| `Vector_Only` | 0.875 | 0.729 | 0.791 | 1689.29 |
| `Hybrid_RRF` | 0.500 | 0.438 | 0.535 | 494.89 |
| `Hybrid_RRF_Rerank` | 0.875 | 0.750 | 0.734 | 1002.02 |
