"""基于 rank-bm25 标准库的稀疏检索器包装，提供中英字符 n-gram 与自定义分词适配。

在中文护肤品别名匹配中，传统基于词典的分词容易切碎生僻品牌或英文缩写(如"B5"、"VC")。
本模块通过将文本标准化并生成多尺度字符 n-gram(1-gram, 2-gram, 3-gram)，
使得 BM25Plus 算法能够精确捕获子串重叠与拼写变体，极大提升了对用户口语简称与错别字的召回鲁棒性。
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence

from rank_bm25 import BM25Plus

_PUNCT = re.compile(
    r"[\s\u3000，。！？、；：,.!?;:()（）【】\[\]「」『』\"'“”‘’\-_/\\]+"
)


def normalize(text: str) -> str:
    """去除输入文本中的所有标点符号与空白字符，并转为小写。

    入参说明:
        text: 待处理的原始文本。

    返回值:
        清洗后的紧凑小写字符串。
    """
    return _PUNCT.sub("", (text or "").lower())


def ngrams(text: str, ns: tuple[int, ...] = (1, 2, 3)) -> list[str]:
    """对清洗后的文本生成指定阶数的滑动字符 n-gram 词元切片列表。

    入参说明:
        text: 原始文本字符串。
        ns: 需要生成的 n-gram 阶数元组，默认为 (1, 2, 3)。

    返回值:
        生成的全部 n-gram 词元列表。
    """
    t = normalize(text)
    out: list[str] = []
    for n in ns:
        if len(t) >= n:
            out.extend(t[i : i + n] for i in range(len(t) - n + 1))
        elif n == 1:
            out.extend(t)
    return out


class TokenBM25:
    """围绕标准库 BM25Plus 的稀疏检索基类。

    使用 delta=0.0 保证单文档或高 df 语料下 IDF 始终非负，且未命中文档严格返回 0.0；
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
        """初始化 TokenBM25 检索实例。

        入参说明:
            docs: 待建立倒排索引的目标文档序列。
            tokenizer: 将单个文本转换为词元列表的切分函数。
            k1: BM25 词频饱和度参数，控制词频对得分的影响上限。
            b: BM25 文档长度惩罚系数，取值在 0 到 1 之间。
        """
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
        """计算指定查询字符串对语料库中所有文档的 BM25 匹配得分。

        入参说明:
            query: 用户输入的查询文本。

        返回值:
            与索引文档顺序一一对应的浮点数匹配得分列表。
        """
        if self._engine is None:
            return [0.0] * self._doc_count
        q_tokens = self._tokenizer(query)
        if not q_tokens:
            return [0.0] * self._doc_count
        return [float(s) for s in self._engine.get_scores(q_tokens)]


class BM25(TokenBM25):
    """基于字符 n-gram 分词与标准库 BM25Plus 的稀疏检索器。"""

    def __init__(
        self,
        docs: Sequence[str],
        k1: float = 1.5,
        b: float = 0.75,
        ns: tuple[int, ...] = (1, 2, 3),
    ) -> None:
        """初始化基于字符 n-gram 的 BM25 检索器。

        入参说明:
            docs: 目标文档集合。
            k1: 词频饱和度参数。
            b: 文档长度归一化参数。
            ns: 字符分词窗口大小元组，默认为 (1, 2, 3)。
        """
        self.ns = ns
        super().__init__(
            docs,
            tokenizer=lambda text: ngrams(text, ns),
            k1=k1,
            b=b,
        )
