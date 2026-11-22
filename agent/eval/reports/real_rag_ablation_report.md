# 60 份分级真实公开文档 RAG 解析与检索消融报告

- 文档集: `eval/datasets/real_rag_docs/{easy,medium,hard,long_docs}/`（共 **60** 份）
- 成功入库文档: **59/60** 份，共 **1959** 个 Parent-Child 切片
- 语料向量化总耗时 (`BAAI/bge-m3`, 1959 chunks): **102911.1 ms**
- 评测问题数: **40**（Easy 10 + Medium 10 + Hard 10 + Long_Docs 10）

## 1. Docling 分级解析统计

| 难度 | 文件数 | 成功/失败 | 平均耗时 (ms) | 总字符数 | 总表格行 | 总切片数 | 失败文件 |
|---|---:|---|---:|---:|---:|---:|---|
| `easy` | 10 | 10/0 | 1888.1 | 32854 | 17 | 58 | None |
| `medium` | 10 | 10/0 | 4004.3 | 47196 | 187 | 68 | None |
| `hard` | 10 | 9/1 | 6295.3 | 17858 | 64 | 40 | `unstructured_contains_pictures.docx` (RuntimeError: Pipeline SimplePipeline failed) |
| `long_docs` | 30 | 30/0 | 35266.8 | 1562189 | 1548 | 1793 | None |

## 2. 总体检索策略消融对比 (40 Queries, k=3)

| 策略 | Recall@3 | MRR@3 | NDCG@3 | Avg Latency (ms) | 未命中 (Misses) |
|---|---:|---:|---:|---:|---|
| `BM25_Only` | 0.575 (23/40) | 0.483 | 0.483 | 94.4 | E01(top1=docling_east_asian_lists), E02(top1=docling_east_asian_lists), E04(top1=docling_east_asian_lists), E05(top1=docling_east_asian_lists), E06(top1=docling_east_asian_lists), M06(top1=arxiv_long_25_1312.1401v3), M07(top1=arxiv_long_25_1312.1401v3), M09(top1=arxiv_long_06_2610.08086v1), M10(top1=unstructured_layout_parser_paper), H01(top1=docling_east_asian_lists), H02(top1=docling_east_asian_lists), H05(top1=docling_east_asian_lists), H09(top1=docling_wrapped_table_rows), L01(top1=docling_east_asian_lists), L07(top1=docling_east_asian_lists), L09(top1=arxiv_long_12_2510.00055v2), L10(top1=arxiv_long_16_2302.11950v1) |
| `Vector_Only` | 0.875 (35/40) | 0.804 | 0.775 | 10.4 | M09(top1=markitdown_multipage_repair_inv), L01(top1=arxiv_long_07_2605.04098v1), L04(top1=arxiv_long_20_2609.29341v1), L07(top1=arxiv_long_27_2501.18782v1), L10(top1=arxiv_long_16_2302.11950v1) |
| `Hybrid_RRF` | 0.800 (32/40) | 0.662 | 0.654 | 104.9 | E01(top1=oumere_glossary), E04(top1=oumere_llms), M06(top1=arxiv_long_09_2503.14911v2), M10(top1=docling_rich_tables_01), H05(top1=docling_east_asian_lists), L01(top1=docling_east_asian_lists), L07(top1=arxiv_long_27_2501.18782v1), L10(top1=arxiv_long_16_2302.11950v1) |
| `Hybrid_RRF_Rerank` | 0.825 (33/40) | 0.771 | 0.734 | 768.9 | M02(top1=docling_rich_tables_01), L01(top1=arxiv_long_07_2605.04098v1), L04(top1=arxiv_long_20_2609.29341v1), L06(top1=arxiv_long_25_1312.1401v3), L07(top1=arxiv_long_27_2501.18782v1), L09(top1=arxiv_long_12_2510.00055v2), L10(top1=arxiv_long_16_2302.11950v1) |

## 3. 分难度梯度检索表现 (Easy / Medium / Hard / Long_Docs, k=3)

| 难度 | 策略 | Recall@3 | MRR@3 | NDCG@3 |
|---|---|---:|---:|---:|
| `easy` | `BM25_Only` | 0.500 (5/10) | 0.400 | 0.402 |
| `easy` | `Vector_Only` | 1.000 (10/10) | 1.000 | 0.953 |
| `easy` | `Hybrid_RRF` | 0.800 (8/10) | 0.700 | 0.677 |
| `easy` | `Hybrid_RRF_Rerank` | 1.000 (10/10) | 0.933 | 0.911 |
| `medium` | `BM25_Only` | 0.600 (6/10) | 0.550 | 0.563 |
| `medium` | `Vector_Only` | 0.900 (9/10) | 0.717 | 0.705 |
| `medium` | `Hybrid_RRF` | 0.800 (8/10) | 0.700 | 0.672 |
| `medium` | `Hybrid_RRF_Rerank` | 0.900 (9/10) | 0.850 | 0.771 |
| `hard` | `BM25_Only` | 0.600 (6/10) | 0.550 | 0.492 |
| `hard` | `Vector_Only` | 1.000 (10/10) | 0.950 | 0.878 |
| `hard` | `Hybrid_RRF` | 0.900 (9/10) | 0.683 | 0.668 |
| `hard` | `Hybrid_RRF_Rerank` | 1.000 (10/10) | 0.900 | 0.855 |
| `long_docs` | `BM25_Only` | 0.600 (6/10) | 0.433 | 0.476 |
| `long_docs` | `Vector_Only` | 0.600 (6/10) | 0.550 | 0.563 |
| `long_docs` | `Hybrid_RRF` | 0.700 (7/10) | 0.567 | 0.600 |
| `long_docs` | `Hybrid_RRF_Rerank` | 0.400 (4/10) | 0.400 | 0.400 |
