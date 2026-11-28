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
