"""基于字符级 N-Gram 与 BM25Plus 的中英文混合稀疏检索子包。

本子包封装了围绕标准库 rank-bm25 的 TokenBM25 与多尺度字符切片 BM25 实现，
供记忆仓储(memory_repo)、中文分词检索(zh_tokenizer)以及多源证据检索器(evidence/retrievers)统一复用，
解决口语缩写、中英混排词元及短语料下 IDF 负值问题。
"""

from __future__ import annotations

from Mojing.product_resolver.bm25 import BM25, TokenBM25, ngrams, normalize

__all__ = ["BM25", "TokenBM25", "ngrams", "normalize"]
