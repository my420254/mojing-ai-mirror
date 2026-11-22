"""Enterprise Layer-2 Entity Resolver for SkinVault product catalog.

Maps colloquial user mentions, nicknames, typos, and multi-turn pronouns
("那个蓝胖子", "Olay小白瓶", "1511号谷雨面霜", "它能和A醇一起用吗")
to canonical `product_id` entries before Layer-1 SQL or Layer-3 RAG execution.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

from Mojing.product_resolver.bm25 import BM25, normalize
from Mojing.product_resolver.catalog import Product

EmbedFn = Callable[[list[str]], list[list[float]]]
RerankFn = Callable[[str, list[str]], list[float]]


@dataclass(frozen=True, slots=True)
class ResolverConfig:
    rrf_k: int = 20
    vec_weight: float = 0.55
    bm25_weight: float = 0.45
    exact_alias_boost: float = 0.35
    substring_alias_boost: float = 0.18
    abstain_threshold: float = 0.012
    rerank_top_n: int = 5
    rerank_abstain_threshold: float = 0.15


@dataclass(frozen=True, slots=True)
class Candidate:
    product: Product
    score: float
    bm25_score: float = 0.0
    dense_score: float = 0.0
    alias_boost: float = 0.0
    rerank_score: float | None = None


@dataclass(frozen=True, slots=True)
class ResolveResult:
    query: str
    rewritten_query: str
    abstained: bool
    top_product: Product | None
    candidates: tuple[Candidate, ...] = field(default_factory=tuple)
    reason: str = "resolved"


_PRONOUN_CUES = (
    "它",
    "这个",
    "这款",
    "那瓶",
    "那个",
    "这瓶",
    "第一瓶",
    "第二个",
    "刚才那",
    "上面那",
)


def _cosine(a: Sequence[float], b: Sequence[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a)) or 1.0
    nb = math.sqrt(sum(y * y for y in b)) or 1.0
    return dot / (na * nb)


class ProductResolver:
    """混合实体对齐求解器：Query 改写 -> 作用域过滤 -> BM25 + 稠密向量 + 别名加权 -> RRF 融合 -> 重排 -> 拒识门控。"""

    def __init__(
        self,
        catalog: Sequence[Product],
        *,
        config: ResolverConfig | None = None,
        embed_fn: EmbedFn | None = None,
        rerank_fn: RerankFn | None = None,
        product_embeddings: dict[str, list[float]] | None = None,
    ) -> None:
        self.catalog: list[Product] = list(catalog)
        self.by_id: dict[str, Product] = {p.id: p for p in self.catalog}
        self.config = config or ResolverConfig()
        self._embed_fn = embed_fn
        self._rerank_fn = rerank_fn
        self._docs = [
            p.rerank_doc() + " " + " ".join(p.surfaces()) for p in self.catalog
        ]
        self._bm25 = BM25(self._docs)
        self._embeddings: dict[str, list[float]] = dict(product_embeddings or {})

    def rewrite_query(self, query: str, history: Sequence[str] | None = None) -> str:
        q = (query or "").strip()
        if not history:
            return q
        needs_coref = any(cue in q for cue in _PRONOUN_CUES) or len(q) <= 8
        if not needs_coref:
            return q
        mentioned: list[str] = []
        hist_text = " ".join(history)
        for p in self.catalog:
            for surf in p.surfaces():
                if len(surf) >= 2 and surf in hist_text:
                    mentioned.append(p.official)
                    break
        if mentioned:
            return f"{q} (上下文提及产品: {' '.join(mentioned[:3])})"
        return f"{' '.join(history[-2:])} {q}"

    def resolve(
        self,
        query: str,
        *,
        history: Sequence[str] | None = None,
        scope_ids: Sequence[str] | None = None,
        top_k: int = 5,
    ) -> ResolveResult:
        rewritten = self.rewrite_query(query, history)
        q_norm = normalize(rewritten)
        raw_q_norm = normalize(query)

        allowed_indices = [
            i
            for i, p in enumerate(self.catalog)
            if not scope_ids or p.id in set(scope_ids)
        ]
        if not allowed_indices:
            return ResolveResult(
                query=query,
                rewritten_query=rewritten,
                abstained=True,
                top_product=None,
                candidates=(),
                reason="empty_scope",
            )

        bm25_all = self._bm25.scores(rewritten)

        q_vec: list[float] | None = None
        if self._embed_fn is not None and self._embeddings:
            try:
                q_vec = self._embed_fn([rewritten])[0]
            except Exception:
                q_vec = None

        bm25_ranked = sorted(
            allowed_indices,
            key=lambda idx: bm25_all[idx],
            reverse=True,
        )
        bm25_rank_map = {
            idx: rank + 1 for rank, idx in enumerate(bm25_ranked) if bm25_all[idx] > 0
        }

        dense_scores: dict[int, float] = {}
        dense_rank_map: dict[int, int] = {}
        if q_vec is not None:
            for idx in allowed_indices:
                pid = self.catalog[idx].id
                pvec = self._embeddings.get(pid)
                if pvec:
                    dense_scores[idx] = _cosine(q_vec, pvec)
            dense_ranked = sorted(
                allowed_indices, key=lambda i: dense_scores.get(i, 0.0), reverse=True
            )
            dense_rank_map = {idx: r + 1 for r, idx in enumerate(dense_ranked)}

        candidates: list[Candidate] = []
        for idx in allowed_indices:
            product = self.catalog[idx]
            b_score = bm25_all[idx]
            d_score = dense_scores.get(idx, 0.0)

            rrf = 0.0
            if idx in bm25_rank_map:
                rrf += self.config.bm25_weight / (
                    self.config.rrf_k + bm25_rank_map[idx]
                )
            if idx in dense_rank_map and d_score > 0.35:
                rrf += self.config.vec_weight / (
                    self.config.rrf_k + dense_rank_map[idx]
                )

            boost = 0.0
            for surf in product.surfaces():
                sn = normalize(surf)
                if not sn or len(sn) < 2:
                    continue
                if sn == raw_q_norm or sn in raw_q_norm:
                    boost = max(boost, self.config.exact_alias_boost)
                elif sn in q_norm:
                    boost = max(boost, self.config.substring_alias_boost)

            total = rrf + boost
            candidates.append(
                Candidate(
                    product=product,
                    score=round(total, 6),
                    bm25_score=round(b_score, 4),
                    dense_score=round(d_score, 4),
                    alias_boost=round(boost, 4),
                )
            )

        candidates.sort(
            key=lambda c: (c.score, c.bm25_score, c.dense_score), reverse=True
        )
        top_candidates = candidates[: max(top_k, self.config.rerank_top_n)]

        if self._rerank_fn is not None and top_candidates:
            try:
                docs = [c.product.rerank_doc() for c in top_candidates]
                r_scores = self._rerank_fn(rewritten, docs)
                reranked: list[Candidate] = []
                for c, rs in zip(top_candidates, r_scores):
                    combined = 0.65 * float(rs) + 0.35 * min(1.0, c.score * 2.5)
                    reranked.append(
                        Candidate(
                            product=c.product,
                            score=round(combined, 6),
                            bm25_score=c.bm25_score,
                            dense_score=c.dense_score,
                            alias_boost=c.alias_boost,
                            rerank_score=round(float(rs), 4),
                        )
                    )
                reranked.sort(key=lambda c: c.score, reverse=True)
                top_candidates = reranked[:top_k]
            except Exception:
                top_candidates = top_candidates[:top_k]
        else:
            top_candidates = top_candidates[:top_k]

        if not top_candidates:
            return ResolveResult(query, rewritten, True, None, (), "no_candidates")

        best = top_candidates[0]
        if best.rerank_score is not None:
            if (
                best.rerank_score < self.config.rerank_abstain_threshold
                and best.alias_boost == 0.0
            ):
                return ResolveResult(
                    query,
                    rewritten,
                    True,
                    None,
                    tuple(top_candidates),
                    "below_rerank_threshold",
                )
        else:
            if best.score < self.config.abstain_threshold or (
                best.bm25_score < 2.2
                and best.alias_boost == 0.0
                and best.dense_score < 0.55
            ):
                return ResolveResult(
                    query,
                    rewritten,
                    True,
                    None,
                    tuple(top_candidates),
                    "below_hybrid_threshold",
                )

        return ResolveResult(
            query=query,
            rewritten_query=rewritten,
            abstained=False,
            top_product=best.product,
            candidates=tuple(top_candidates),
            reason="resolved",
        )
