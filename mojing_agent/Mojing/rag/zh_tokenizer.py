from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Callable, Sequence

_CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]+")
_ASCII_CODE_RE = re.compile(r"[a-zA-Z][a-zA-Z0-9_\-\.]*[a-zA-Z0-9]|[a-zA-Z0-9]+(?:[./\-][a-zA-Z0-9]+)*")
_SAFE_TS_TOKEN_RE = re.compile(r"^[a-z0-9_\u4e00-\u9fff]+$")

_CJK_STOPWORDS: frozenset[str] = frozenset(
    {
        "请问",
        "一下",
        "我想",
        "想问",
        "帮我",
        "看看",
        "查查",
        "之前",
        "以前",
        "我的",
        "现在",
        "目前",
        "怎么",
        "怎样",
        "如何",
        "什么",
        "哪些",
        "哪个",
        "是不是",
        "能不能",
        "可以",
        "多少",
        "具体",
        "数值",
        "正常",
        "里面",
        "时候",
        "是否",
        "以及",
        "或者",
        "关于",
        "我们",
        "你们",
        "他们",
    }
)

_EN_STOPWORDS: frozenset[str] = frozenset(
    {
        "the",
        "and",
        "for",
        "that",
        "this",
        "with",
        "from",
        "what",
        "which",
        "where",
        "when",
        "how",
        "why",
        "are",
        "was",
        "were",
        "can",
        "does",
        "into",
        "about",
        "above",
        "before",
        "after",
        "inside",
        "table",
    }
)

_GENERIC_REPORT_META: frozenset[str] = frozenset(
    {
        "检测",
        "结果",
        "报告",
        "记录",
        "检查",
        "化验",
        "化验单",
        "体检",
        "测定",
        "指标",
        "情况",
        "问题",
        "改善",
        "方案",
        "去年",
        "今年",
        "最新",
    }
)

_MIXED_DOMAIN_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"25[-—\s]*羟基维生素\s*d", re.IGNORECASE), "25羟基维生素d"),
    (re.compile(r"异维\s*a\s*酸", re.IGNORECASE), "异维a酸"),
    (re.compile(r"左旋维\s*c", re.IGNORECASE), "左旋维c"),
    (re.compile(r"原型维\s*c", re.IGNORECASE), "原型维c"),
    (re.compile(r"维生素\s*b\s*5", re.IGNORECASE), "维生素b5"),
    (re.compile(r"泛醇\s*b\s*5", re.IGNORECASE), "泛醇b5"),
    (re.compile(r"维生素\s*c", re.IGNORECASE), "维生素c"),
    (re.compile(r"维\s*a\s*醇", re.IGNORECASE), "维a醇"),
    (re.compile(r"维\s*a\s*酸", re.IGNORECASE), "维a酸"),
    (re.compile(r"双能\s*x\s*线", re.IGNORECASE), "双能x线"),
    (re.compile(r"(?<![a-z0-9])a\s*醇", re.IGNORECASE), "a醇"),
    (re.compile(r"(?<![a-z0-9])a\s*醛", re.IGNORECASE), "a醛"),
    (re.compile(r"(?<![a-z0-9])维\s*c", re.IGNORECASE), "维c"),
    (re.compile(r"m22", re.IGNORECASE), "m22"),
    (re.compile(r"aopt", re.IGNORECASE), "aopt"),
)

_DOMAIN_DICT: frozenset[str] = frozenset(
    {
        "谷丙转氨酶",
        "丙氨酸氨基转移酶",
        "谷草转氨酶",
        "天门冬氨酸氨基转移酶",
        "促甲状腺激素",
        "左甲状腺素",
        "左甲状腺素钠",
        "游离脂肪酸",
        "酸性保护膜",
        "甲基异噻唑啉酮",
        "羟丙基四氢吡喃三醇",
        "苯乙基间苯二酚",
        "视黄醇棕榈酸酯",
        "低密度脂蛋白胆固醇",
        "低密度脂蛋白",
        "经表皮失水率",
        "角质层含水量",
        "左室射血分数",
        "幽门螺杆菌",
        "核磁共振",
        "呼气试验",
        "骨密度",
        "甘油三酯",
        "性激素六项",
        "血清肌酐",
        "肝肾功能",
        "肾功能",
        "肝功能",
        "胰岛素",
        "空腹血糖",
        "糖化血红蛋白",
        "过敏原",
        "斑贴",
        "强阳性",
        "光子嫩肤",
        "果酸换肤",
        "超光子",
        "水杨酸",
        "壬二酸",
        "果酸",
        "甘醇酸",
        "杏仁酸",
        "乳糖酸",
        "烟酰胺",
        "视黄醇",
        "维a酸",
        "维a醇",
        "异维a酸",
        "a醇",
        "a醛",
        "维c",
        "维生素c",
        "维生素b5",
        "泛醇b5",
        "25羟基维生素d",
        "双能x线",
        "阿达帕林",
        "过氧苯甲酰",
        "左旋维c",
        "原型维c",
        "神经酰胺",
        "角鲨烷",
        "玻色因",
        "蓝铜胜肽",
        "六胜肽",
        "棕榈酰三肽",
        "光甘草定",
        "传明酸",
        "氨甲环酸",
        "熊果苷",
        "依克多因",
        "积雪草",
        "透明质酸",
        "玻尿酸",
        "泛醇",
        "阿魏酸",
        "麦角硫因",
        "辅酶",
        "变性乙醇",
        "防腐剂",
        "重金属",
        "香料",
        "孕期",
        "备孕",
        "妊娠",
        "哺乳期",
        "致畸",
        "窦性心律",
        "心电图",
        "高血压",
        "血压",
        "偏高",
        "偏低",
        "偏干",
        "混合肌",
        "油痘肌",
        "敏感肌",
        "玫瑰痤疮",
        "黑头",
        "闭口",
        "色沉",
        "痘印",
        "红斑",
        "屏障",
        "角质层",
        "鞘磷脂",
        "绿茶多酚",
        "银屑病",
        "白膜",
        "黑绷带",
        "小棕瓶",
        "理肤泉",
        "珂润",
        "修丽可",
        "怡丽丝尔",
        "安热沙",
        "薇诺娜",
        "适乐肤",
        "至本",
        "敷尔佳",
        "水光针",
        "热玛吉",
        "微针",
        "术后",
        "无菌",
        "停用",
        "耐受",
        "不耐受",
        "刺激",
        "刺痛",
        "泛红",
        "脱皮",
        "防晒",
        "卸妆",
        "洁面",
        "精华",
        "面霜",
        "眼霜",
    }
)
_MAX_DICT_LEN = max((len(w) for w in _DOMAIN_DICT), default=8)


def _segment_cjk_run(run: str, *, include_ngrams: bool) -> list[str]:
    tokens: list[str] = []
    n = len(run)
    i = 0
    while i < n:
        matched = ""
        upper = min(_MAX_DICT_LEN, n - i)
        for length in range(upper, 1, -1):
            cand = run[i : i + length]
            if cand in _DOMAIN_DICT or cand in _CJK_STOPWORDS:
                matched = cand
                break
        if matched:
            if matched not in _CJK_STOPWORDS:
                tokens.append(matched)
                if include_ngrams and len(matched) > 3:
                    for k in range(len(matched) - 1):
                        tokens.append(matched[k : k + 2])
            i += len(matched)
        else:
            if i + 1 < n:
                bg = run[i : i + 2]
                if bg not in _CJK_STOPWORDS:
                    tokens.append(bg)
            i += 1
    if include_ngrams and n >= 2:
        for k in range(n - 1):
            bg = run[k : k + 2]
            if bg not in _CJK_STOPWORDS:
                tokens.append(bg)
    return tokens


def _sanitize_lexeme(raw: str) -> list[str]:
    low = str(raw or "").strip().lower()
    if not low:
        return []
    out: list[str] = []
    compact = re.sub(r"[^a-z0-9_\u4e00-\u9fff]+", "", low)
    if compact and _SAFE_TS_TOKEN_RE.match(compact):
        out.append(compact)
    parts = [p for p in re.split(r"[^a-z0-9_\u4e00-\u9fff]+", low) if p]
    for p in parts:
        if _SAFE_TS_TOKEN_RE.match(p):
            out.append(p)
    return out


def tokenize_rag_terms(
    text: str,
    *,
    include_ngrams: bool = True,
    dedupe: bool = False,
) -> list[str]:
    raw = str(text or "")
    if not raw.strip():
        return []

    tokens: list[str] = []
    for pat, canonical in _MIXED_DOMAIN_PATTERNS:
        if pat.search(raw):
            tokens.append(canonical)

    for run in _CJK_RUN_RE.findall(raw):
        tokens.extend(_segment_cjk_run(run, include_ngrams=include_ngrams))

    without_cjk = _CJK_RUN_RE.sub(" ", raw)
    for m in _ASCII_CODE_RE.finditer(without_cjk):
        word = m.group(0).lower()
        if word in _EN_STOPWORDS:
            continue
        tokens.extend(_sanitize_lexeme(word))

    filtered = [
        t
        for t in tokens
        if t
        and t not in _CJK_STOPWORDS
        and t not in _EN_STOPWORDS
        and _SAFE_TS_TOKEN_RE.match(t)
    ]
    if not dedupe:
        return filtered
    seen: set[str] = set()
    uniq: list[str] = []
    for tok in filtered:
        if tok not in seen:
            seen.add(tok)
            uniq.append(tok)
    return uniq


def tokenize_for_tsvector(text: str) -> str:
    return " ".join(tokenize_rag_terms(text, include_ngrams=True, dedupe=False))


def build_or_tsquery(query: str, *, max_terms: int = 24) -> str:
    raw_terms = tokenize_rag_terms(query, include_ngrams=True, dedupe=True)
    prioritized = sorted(
        raw_terms,
        key=lambda t: (
            2 if (t in _DOMAIN_DICT or any(ch.isdigit() for ch in t) or t.isascii()) else 1,
            len(t),
        ),
        reverse=True,
    )[: max(1, int(max_terms))]
    safe = [t for t in prioritized if _SAFE_TS_TOKEN_RE.match(t)]
    return " | ".join(safe)


def segmented_lexical_coverage(query: str, text: str) -> float:
    q_terms = [
        t
        for t in tokenize_rag_terms(query, include_ngrams=False, dedupe=True)
        if len(t) >= 2
    ]
    if not q_terms:
        q_terms = [
            t
            for t in tokenize_rag_terms(query, include_ngrams=True, dedupe=True)
            if len(t) >= 2
        ]
    if not q_terms:
        return 0.0
    hay_terms = set(tokenize_rag_terms(text, include_ngrams=True, dedupe=True))
    hay_raw = re.sub(r"[^a-z0-9_\u4e00-\u9fff]+", "", str(text or "").lower())

    total_weight = 0.0
    hit_weight = 0.0
    for term in q_terms:
        if term in _GENERIC_REPORT_META:
            w = 0.15
        elif term in _DOMAIN_DICT or any(c.isdigit() for c in term) or len(term) >= 4:
            w = 2.5
        else:
            w = 1.0
        total_weight += w
        if term in hay_terms or (not term.isascii() and len(term) >= 2 and term in hay_raw):
            hit_weight += w
    return hit_weight / total_weight if total_weight > 0.0 else 0.0


_BM25_PUNCT = re.compile(
    r"[\s\u3000，。！？、；：,.!?;:()（）【】\[\]「」『』\"'“”‘’\-_/\\]+"
)


def normalize_bm25_text(text: str) -> str:
    return _BM25_PUNCT.sub("", (text or "").lower())


def bm25_ngrams(text: str, ns: tuple[int, ...] = (1, 2, 3)) -> list[str]:
    t = normalize_bm25_text(text)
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
        self._doc_freqs: list[Counter[str]] = [Counter(t) for t in corpus_tokens]
        self._doc_lens: list[int] = [len(t) for t in corpus_tokens]
        non_empty = any(self._doc_lens)
        if not docs_list or not non_empty:
            self._avgdl = 0.0
            self._idf: dict[str, float] = {}
        else:
            self._avgdl = sum(self._doc_lens) / self._doc_count
            df: Counter[str] = Counter()
            for freq_map in self._doc_freqs:
                for term in freq_map:
                    df[term] += 1
            self._idf = {
                term: math.log((self._doc_count + 1) / count)
                for term, count in df.items()
            }

    def scores(self, query: str) -> list[float]:
        if not self._idf:
            return [0.0] * self._doc_count
        q_tokens = self._tokenizer(query)
        if not q_tokens:
            return [0.0] * self._doc_count
        avgdl = self._avgdl or 1.0
        k1 = self.k1
        b = self.b
        out: list[float] = []
        for idx in range(self._doc_count):
            doc_freq = self._doc_freqs[idx]
            dl = self._doc_lens[idx]
            norm = k1 * (1.0 - b + b * dl / avgdl)
            score = 0.0
            for term in q_tokens:
                tf = doc_freq.get(term, 0)
                if tf <= 0:
                    continue
                idf = self._idf.get(term, 0.0)
                score += idf * (tf * (k1 + 1.0)) / (tf + norm)
            out.append(score)
        return out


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
            tokenizer=lambda text: bm25_ngrams(text, ns),
            k1=k1,
            b=b,
        )


def rank_bm25_texts(
    query: str,
    corpus: Sequence[str],
    *,
    k1: float = 1.5,
    b: float = 0.75,
) -> list[float]:
    return TokenBM25(
        corpus,
        tokenizer=lambda text: tokenize_rag_terms(text, include_ngrams=True, dedupe=False),
        k1=k1,
        b=b,
    ).scores(query)


class SegmentedBM25:

    def __init__(self, docs: Sequence[str], k1: float = 1.5, b: float = 0.75) -> None:
        self._bm25 = TokenBM25(
            docs,
            tokenizer=lambda text: tokenize_rag_terms(text, include_ngrams=True, dedupe=False),
            k1=k1,
            b=b,
        )
        self.k1 = k1
        self.b = b

    def scores(self, query: str) -> list[float]:
        return self._bm25.scores(query)
