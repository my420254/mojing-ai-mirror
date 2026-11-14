"""Pure-Python BM25 over character n-grams (no jieba/numpy needed; Chinese brand names are short)."""
from __future__ import annotations

import math
import re
from collections import Counter

_PUNCT = re.compile(r"[\s\u3000，。！？、；：,.!?;:()（）【】\[\]「」『』\"'“”‘’\-_/\\]+")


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


class BM25:
    def __init__(self, docs: list[str], k1: float = 1.5, b: float = 0.75) -> None:
        self.k1, self.b = k1, b
        self.tf = [Counter(ngrams(d)) for d in docs]
        self.len = [sum(c.values()) for c in self.tf]
        self.avg = (sum(self.len) / len(self.len)) if self.len else 0.0
        df: Counter[str] = Counter()
        for c in self.tf:
            df.update(c.keys())
        n = len(docs)
        self.idf = {t: math.log(1 + (n - d + 0.5) / (d + 0.5)) for t, d in df.items()}

    def scores(self, query: str) -> list[float]:
        q = ngrams(query)
        out = []
        for tf, dl in zip(self.tf, self.len):
            s = 0.0
            for t in q:
                f = tf.get(t)
                if not f:
                    continue
                s += self.idf.get(t, 0.0) * f * (self.k1 + 1) / (f + self.k1 * (1 - self.b + self.b * dl / (self.avg or 1.0)))
            out.append(s)
        return out
