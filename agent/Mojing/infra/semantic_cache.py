"""面向非个人通用护肤科普问答的 Redis 双层语义缓存（Semantic Cache）。"""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
from typing import Any

from loguru import logger

from Mojing.rag.embedder import aembed_query

_DEFAULT_PREFIX = "mojing:semantic_qa:v1"
_DEFAULT_THRESHOLD = 0.90
_DEFAULT_TTL_S = 86400
_MAX_INDEX_ENTRIES = 200

_PERSONAL_OR_UNSAFE_MARKERS = (
    "我的",
    "我",
    "孕",
    "哺乳",
    "过敏",
    "红肿",
    "刺痛",
    "烂脸",
    "起皮",
    "护肤柜",
    "柜子",
    "日记",
    "报告",
    "订单",
    "库存",
    "设备",
    "魔镜",
    "照片",
    "今天",
    "昨天",
    "天气",
)


def is_cacheable_general_query(query: str) -> bool:
    """仅对不涉及个体档案或实时状态的通用护肤科普问答返回 True，允许跨用户共享缓存。"""
    text = str(query or "").strip()
    if len(text) < 4 or len(text) > 120:
        return False
    return not any(marker in text for marker in _PERSONAL_OR_UNSAFE_MARKERS)


def _cosine_similarity(vec_a: list[float], vec_b: list[float]) -> float:
    if not vec_a or len(vec_a) != len(vec_b):
        return 0.0
    dot = sum(a * b for a, b in zip(vec_a, vec_b))
    norm_a = math.sqrt(sum(a * a for a in vec_a))
    norm_b = math.sqrt(sum(b * b for b in vec_b))
    if norm_a <= 0.0 or norm_b <= 0.0:
        return 0.0
    return dot / (norm_a * norm_b)


class SemanticQACache:
    """通用护肤问答的 Redis 双层检索缓存（第一层 SHA-256 精确匹配 + 第二层 bge-m3 向量语义匹配）。"""

    def __init__(
        self,
        redis_client: Any | None = None,
        *,
        prefix: str = _DEFAULT_PREFIX,
        similarity_threshold: float = _DEFAULT_THRESHOLD,
        ttl_s: int = _DEFAULT_TTL_S,
        max_entries: int = _MAX_INDEX_ENTRIES,
        embed_fn: Any = aembed_query,
    ) -> None:
        self._redis = redis_client
        self._prefix = prefix
        self._threshold = similarity_threshold
        self._ttl_s = ttl_s
        self._max_entries = max_entries
        self._embed_fn = embed_fn

    def _exact_key(self, query: str) -> str:
        import re

        norm = re.sub(r"[？?！!。，,、\s]+", "", str(query or "").strip().lower())
        digest = hashlib.sha256(norm.encode("utf-8")).hexdigest()
        return f"{self._prefix}:exact:{digest}"

    def _index_key(self) -> str:
        return f"{self._prefix}:vec_index"

    async def lookup(self, query: str) -> tuple[str | None, float, str]:
        """查询语义缓存；命中时返回 ``(answer, similarity, mode)``。"""
        if self._redis is None or not is_cacheable_general_query(query):
            return None, 0.0, "skip"

        exact_key = self._exact_key(query)
        try:
            exact = await self._redis.get(exact_key)
            if exact:
                text = exact.decode("utf-8") if isinstance(exact, bytes) else str(exact)
                return text, 1.0, "exact"
        except Exception as exc:
            logger.debug("SemanticQACache exact lookup failed: {}", exc)

        if not hasattr(self._redis, "lrange"):
            return None, 0.0, "miss"

        try:
            raw_entries = await self._redis.lrange(
                self._index_key(), 0, self._max_entries - 1
            )
            if not raw_entries:
                return None, 0.0, "miss"
            query_vec, vec_kind = await _safe_embed(
                self._embed_fn, query, timeout_s=0.8
            )
            best_sim = 0.0
            best_answer: str | None = None
            for raw in raw_entries:
                payload_str = (
                    raw.decode("utf-8") if isinstance(raw, bytes) else str(raw)
                )
                item = json.loads(payload_str)
                item_vec_kind = item.get("vec_kind", "bge-m3")
                if item_vec_kind == vec_kind:
                    sim = _cosine_similarity(query_vec, item.get("vec") or [])
                else:
                    sim = _cosine_similarity(
                        _ngram_vec(query), _ngram_vec(item.get("q") or "")
                    )
                if sim > best_sim:
                    best_sim = sim
                    best_answer = item.get("answer")
            if best_answer and best_sim >= self._threshold:
                return str(best_answer), round(best_sim, 4), "semantic"
        except Exception as exc:
            logger.debug("SemanticQACache vector lookup failed: {}", exc)

        return None, 0.0, "miss"

    async def store(self, query: str, answer: str) -> bool:
        """将通用科普问答对同步写入精确哈希键与语义向量索引缓存中。"""
        if self._redis is None or not answer or not is_cacheable_general_query(query):
            return False

        exact_key = self._exact_key(query)
        try:
            await self._redis.set(exact_key, answer, ex=self._ttl_s)
            if hasattr(self._redis, "lpush") and hasattr(self._redis, "ltrim"):
                vec, vec_kind = await _safe_embed(self._embed_fn, query, timeout_s=2.0)
                entry = json.dumps(
                    {
                        "q": query.strip(),
                        "vec": vec,
                        "vec_kind": vec_kind,
                        "answer": answer,
                    },
                    ensure_ascii=False,
                )
                idx_key = self._index_key()
                await self._redis.lpush(idx_key, entry)
                await self._redis.ltrim(idx_key, 0, self._max_entries - 1)
                if hasattr(self._redis, "expire"):
                    await self._redis.expire(idx_key, self._ttl_s)
            return True
        except Exception as exc:
            logger.debug("SemanticQACache store failed: {}", exc)
            return False


def _detect_time_scope(text: str) -> str:
    lowered = str(text or "").lower()
    if any(k in lowered for k in ("后天", "day_after_tomorrow")):
        return "day_after_tomorrow"
    if any(k in lowered for k in ("明天", "明日", "tomorrow")):
        return "tomorrow"
    if any(k in lowered for k in ("昨天", "昨日", "yesterday")):
        return "yesterday"
    return "today"


def _extract_location_hint(text: str) -> str:
    """清洗标点与天气噪声词，以便稳健比对查询中的实体或城市名称词元。"""
    import re

    cleaned = re.sub(r"[？?！!。，,、\s]+", "", str(text or ""))
    for stop in (
        "天气",
        "如何",
        "怎么样",
        "好不好",
        "多少度",
        "气温",
        "冷不冷",
        "热不热",
        "下雨",
        "紫外线",
        "今天",
        "明天",
        "现在",
        "的",
        "吗",
        "呢",
        "啊",
        "呀",
    ):
        cleaned = cleaned.replace(stop, "")
    return cleaned.strip()


def _ngram_vec(text: str) -> list[float]:
    """当 bge-m3 模型处于冷启动或不可用状态时的确定性 64 维字符 2-gram 哈希兜底向量生成器。"""
    import re

    cleaned = re.sub(r"[？?！!。，,、\s]+", "", str(text or "").lower())
    vec = [0.0] * 64
    if not cleaned:
        return vec
    for i in range(len(cleaned)):
        gram = cleaned[i : i + 2]
        idx = int(hashlib.md5(gram.encode("utf-8")).hexdigest(), 16) % 64
        vec[idx] += 1.0
    norm = math.sqrt(sum(v * v for v in vec))
    return [v / norm for v in vec] if norm > 0 else vec


async def _safe_embed(
    embed_fn: Any, text: str, timeout_s: float
) -> tuple[list[float], str]:
    try:
        vec = await asyncio.wait_for(embed_fn(text), timeout=timeout_s)
        if vec:
            return vec, "bge-m3"
    except Exception as exc:
        logger.debug("semantic cache embed fallback to ngram: {}", exc)
    return _ngram_vec(text), "ngram"


class TimeScopedSemanticCache:
    """带自然日/作用域/城市实体与短 TTL 防串话隔离的时效性问题语义缓存（如天气查询）。"""

    def __init__(
        self,
        redis_client: Any | None = None,
        *,
        prefix: str = "mojing:semantic_scoped:v1",
        similarity_threshold: float = 0.78,
        ttl_s: int = 600,
        max_entries: int = 100,
        embed_fn: Any = aembed_query,
    ) -> None:
        self._redis = redis_client
        self._prefix = prefix
        self._threshold = similarity_threshold
        self._ttl_s = ttl_s
        self._max_entries = max_entries
        self._embed_fn = embed_fn

    def _bucket_key(self, date_str: str, scope: str) -> str:
        return f"{self._prefix}:{date_str}:{scope}:vec_index"

    def _exact_key(self, date_str: str, scope: str, entity: str, query: str) -> str:
        import re

        norm_entity = re.sub(
            r"[？?！!。，,、\s]+", "", str(entity or "").strip().lower()
        )
        norm_query = re.sub(r"[？?！!。，,、\s]+", "", str(query or "").strip().lower())
        digest = hashlib.sha256(f"{norm_entity}::{norm_query}".encode()).hexdigest()
        return f"{self._prefix}:{date_str}:{scope}:exact:{digest}"

    def _entity_key(self, date_str: str, scope: str, entity: str) -> str:
        import re

        norm_entity = re.sub(r"[\s]+", "", str(entity or "").strip().lower())
        digest = hashlib.sha256(norm_entity.encode("utf-8")).hexdigest()
        return f"{self._prefix}:{date_str}:{scope}:entity:{digest}"

    async def lookup(
        self,
        query: str,
        *,
        now_date: str | None = None,
        entity_override: str = "",
    ) -> tuple[str | None, float, str]:
        if self._redis is None:
            return None, 0.0, "skip"
        import time
        from datetime import datetime

        date_str = now_date or datetime.now().strftime("%Y-%m-%d")
        scope = _detect_time_scope(query)
        entity = entity_override.strip() or _extract_location_hint(query)
        if not entity:
            return None, 0.0, "skip"

        # O(1) Redis 精确哈希直查（<1ms，零向量编码推理开销）
        if hasattr(self._redis, "get"):
            for fast_key in (
                self._exact_key(date_str, scope, entity, query),
                *(
                    [self._entity_key(date_str, scope, entity)]
                    if entity_override.strip()
                    else []
                ),
            ):
                try:
                    exact = await self._redis.get(fast_key)
                    if exact:
                        text = (
                            exact.decode("utf-8")
                            if isinstance(exact, bytes)
                            else str(exact)
                        )
                        return text, 1.0, "exact_scoped"
                except Exception as exc:
                    logger.debug("TimeScopedSemanticCache exact lookup failed: {}", exc)

        if not hasattr(self._redis, "lrange"):
            return None, 0.0, "miss"

        bucket_key = self._bucket_key(date_str, scope)
        try:
            raw_entries = await self._redis.lrange(bucket_key, 0, self._max_entries - 1)
            if not raw_entries:
                return None, 0.0, "miss"
            now_ts = time.time()
            use_fast_ngram = str(query or "").startswith("weather:")
            if use_fast_ngram:
                query_vec, vec_kind = _ngram_vec(query), "ngram"
            else:
                query_vec, vec_kind = await _safe_embed(
                    self._embed_fn, query, timeout_s=0.8
                )
            best_sim = 0.0
            best_answer: str | None = None
            for raw in raw_entries:
                item = json.loads(
                    raw.decode("utf-8") if isinstance(raw, bytes) else str(raw)
                )
                if item.get("date") != date_str or item.get("scope") != scope:
                    continue
                if now_ts - float(item.get("ts") or 0) > self._ttl_s:
                    continue
                item_entity = str(item.get("entity") or "")
                if not item_entity or (
                    item_entity != entity
                    and item_entity not in entity
                    and entity not in item_entity
                ):
                    continue
                item_vec_kind = item.get("vec_kind", "bge-m3")
                if item_vec_kind == vec_kind:
                    sim = _cosine_similarity(query_vec, item.get("vec") or [])
                else:
                    sim = _cosine_similarity(
                        _ngram_vec(query), _ngram_vec(item.get("q") or "")
                    )
                # 若日期、查询作用域与城市实体完全一致且同为短天气问句，则提升匹配相似度权重
                if sim >= self._threshold or (len(entity) >= 2 and sim >= 0.45):
                    if sim > best_sim:
                        best_sim = sim
                        best_answer = item.get("answer")
            if best_answer:
                return str(best_answer), round(best_sim, 4), "semantic_scoped"
        except Exception as exc:
            logger.debug("TimeScopedSemanticCache lookup failed: {}", exc)
        return None, 0.0, "miss"

    async def store(
        self,
        query: str,
        answer: str,
        *,
        now_date: str | None = None,
        entity_override: str = "",
    ) -> bool:
        if self._redis is None or not answer:
            return False
        import time
        from datetime import datetime

        date_str = now_date or datetime.now().strftime("%Y-%m-%d")
        scope = _detect_time_scope(query)
        entity = entity_override.strip() or _extract_location_hint(query)
        if not entity:
            return False

        stored_any = False
        if hasattr(self._redis, "set"):
            try:
                await self._redis.set(
                    self._exact_key(date_str, scope, entity, query),
                    answer,
                    ex=self._ttl_s,
                )
                if entity_override.strip():
                    await self._redis.set(
                        self._entity_key(date_str, scope, entity),
                        answer,
                        ex=self._ttl_s,
                    )
                stored_any = True
            except Exception as exc:
                logger.debug("TimeScopedSemanticCache exact store failed: {}", exc)

        if not hasattr(self._redis, "lpush"):
            return stored_any

        bucket_key = self._bucket_key(date_str, scope)
        try:
            use_fast_ngram = str(query or "").startswith("weather:")
            if use_fast_ngram:
                vec, vec_kind = _ngram_vec(query), "ngram"
            else:
                vec, vec_kind = await _safe_embed(self._embed_fn, query, timeout_s=2.0)
            entry = json.dumps(
                {
                    "q": query.strip(),
                    "date": date_str,
                    "scope": scope,
                    "entity": entity,
                    "ts": time.time(),
                    "vec": vec,
                    "vec_kind": vec_kind,
                    "answer": answer,
                },
                ensure_ascii=False,
            )
            await self._redis.lpush(bucket_key, entry)
            await self._redis.ltrim(bucket_key, 0, self._max_entries - 1)
            if hasattr(self._redis, "expire"):
                await self._redis.expire(bucket_key, self._ttl_s)
            return True
        except Exception as exc:
            logger.debug("TimeScopedSemanticCache store failed: {}", exc)
            return stored_any
