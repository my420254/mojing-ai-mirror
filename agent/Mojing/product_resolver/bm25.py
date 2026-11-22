"""基于 rank-bm25 标准库的稀疏检索器包装，提供中英字符 n-gram 与自定义分词适配。"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence

from rank_bm25 import BM25Plus

_PUNCT = re.compile(
    r"[\s\u3000，。！？、；：,.!?;:()（）【】\[\]「」『』\"'“”‘’\-_/\\]+"
)


def normalize(text: str) -> str:
    return _PUNCT.sub("", (text or "").lower())


def ngrams(text: str, ns: tuple[int, ...] = (1, 2, 3)) -> list[str]:
    t = normalize(text)
    out: list[str] = []
    for n in ns:
        if len(t) >= n:
            out.extend(t[i : i + n] for i in range(len(t) - n + 1))
        elif n == 1:
            out.extend(t)
    return out


class TokenBM25:
    """围绕标准库 ``rank_bm25.BM25Plus`` 的稀疏检索基类。

    使用 ``delta=0.0`` 保证单文档或高 df 语料下 IDF 始终非负，且未命中文档严格返回 0.0；
    同时在语料为空或全部词元为空时安全返回全零分数，避免除零异常。
    """

    def __init__(
        self,
        docs: Sequence[str],
        *,
        tokenizer: Callable[[str], list[str]],
        k1: float = 1.5,
        b: float = 0.75,
    ) -> None:
        self.k1 = k1
        self.b = b
        self._tokenizer = tokenizer
        docs_list = list(docs)
        self._doc_count = len(docs_list)
        corpus_tokens = [tokenizer(d) for d in docs_list]
        if not docs_list or not any(corpus_tokens):
            self._engine: BM25Plus | None = None
        else:
            self._engine = BM25Plus(corpus_tokens, k1=k1, b=b, delta=0.0)

    def scores(self, query: str) -> list[float]:
        if self._engine is None:
            return [0.0] * self._doc_count
        q_tokens = self._tokenizer(query)
        if not q_tokens:
            return [0.0] * self._doc_count
        return [float(s) for s in self._engine.get_scores(q_tokens)]


class BM25(TokenBM25):
    """基于字符 n-gram 分词与标准库 ``rank_bm25.BM25Plus`` 的稀疏检索器。"""

    def __init__(
        self,
        docs: Sequence[str],
        k1: float = 1.5,
        b: float = 0.75,
        ns: tuple[int, ...] = (1, 2, 3),
    ) -> None:
        self.ns = ns
        super().__init__(
            docs,
            tokenizer=lambda text: ngrams(text, ns),
            k1=k1,
            b=b,
        )
