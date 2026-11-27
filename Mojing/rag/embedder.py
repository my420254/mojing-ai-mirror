"""共享的 BAAI/bge-m3 向量编码与 Cross-Encoder 精排模块(优先调用 SiliconFlow 云端 API，本地模型兜底)。"""

from __future__ import annotations

import asyncio
from collections import OrderedDict
import os
import threading
import time
from collections.abc import Iterable, Sequence

from loguru import logger

DEFAULT_EMBED_MODEL = "BAAI/bge-m3"
EMBED_DIMS = 1024
DEFAULT_RERANK_MODEL = "BAAI/bge-reranker-v2-m3-int8"
DEFAULT_CLOUD_RERANK_MODEL = "BAAI/bge-reranker-v2-m3"
DEFAULT_SILICONFLOW_BASE_URL = "https://api.siliconflow.cn/v1"
_SILICONFLOW_COOLDOWN_S = 300.0
_SILICONFLOW_FAIL_UNTIL = 0.0

_MODEL_LOCK = threading.Lock()
_MODEL_INSTANCE = None
_RERANKER_LOCK = threading.Lock()
_RERANKER_INSTANCE = None

_CACHE_LOCK = threading.Lock()
_EMBED_CACHE: OrderedDict[tuple[str, str], list[float]] = OrderedDict()
_EMBED_CACHE_MAX = 2048
_RERANK_CACHE: OrderedDict[tuple[str, str, str], float] = OrderedDict()
_RERANK_CACHE_MAX = 1024
_HTTP_CLIENTS_BY_LOOP: dict[int, tuple[object, object, float]] = {}


def _get_embedder():
    global _MODEL_INSTANCE
    if _MODEL_INSTANCE is None:
        with _MODEL_LOCK:
            if _MODEL_INSTANCE is None:
                from sentence_transformers import SentenceTransformer

                allow_dl = os.getenv(
                    "MOJING_EMBED_ALLOW_DOWNLOAD", ""
                ).strip().lower() in ("1", "true", "yes")
                if not allow_dl:
                    os.environ.setdefault("HF_HUB_OFFLINE", "1")
                    os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")
                _MODEL_INSTANCE = SentenceTransformer(
                    DEFAULT_EMBED_MODEL,
                    local_files_only=not allow_dl,
                )
    return _MODEL_INSTANCE


def _get_reranker():
    global _RERANKER_INSTANCE
    if _RERANKER_INSTANCE is None:
        with _RERANKER_LOCK:
            if _RERANKER_INSTANCE is None:
                from fastembed.rerank.cross_encoder import TextCrossEncoder

                _RERANKER_INSTANCE = TextCrossEncoder(model_name=DEFAULT_RERANK_MODEL)
    return _RERANKER_INSTANCE


def embed_texts_sync(texts: Sequence[str]) -> list[list[float]]:
    """使用本地 BAAI/bge-m3 模型(1024 维)同步批量生成文本向量嵌入，并写入进程内 LRU 缓存。"""
    cleaned = [str(t or "").strip() or " " for t in texts]
    if not cleaned:
        return []
    results: list[list[float] | None] = [None] * len(cleaned)
    missing_indices: list[int] = []
    missing_texts: list[str] = []
    with _CACHE_LOCK:
        for idx, text in enumerate(cleaned):
            key = (DEFAULT_EMBED_MODEL, text)
            hit = _EMBED_CACHE.get(key)
            if hit is not None:
                _EMBED_CACHE.move_to_end(key)
                results[idx] = hit
            else:
                missing_indices.append(idx)
                missing_texts.append(text)
    if missing_texts:
        embedder = _get_embedder()
        vecs = embedder.encode(
            missing_texts, normalize_embeddings=True, show_progress_bar=False
        )
        computed = [[float(x) for x in row] for row in vecs]
        with _CACHE_LOCK:
            for idx, txt, vec in zip(missing_indices, missing_texts, computed):
                results[idx] = vec
                key = (DEFAULT_EMBED_MODEL, txt)
                _EMBED_CACHE[key] = vec
                _EMBED_CACHE.move_to_end(key)
                if len(_EMBED_CACHE) > _EMBED_CACHE_MAX:
                    _EMBED_CACHE.popitem(last=False)
    return [r for r in results if r is not None]


def rerank_texts_sync(query: str, texts: Sequence[str]) -> list[float]:
    """使用本地 BAAI/bge-reranker-v2-m3-int8 交叉编码器同步计算 (query, doc) 相关性得分。"""
    cleaned = [str(t or "").strip() or " " for t in texts]
    if not cleaned or not str(query or "").strip():
        return [0.0] * len(cleaned)
    reranker = _get_reranker()
    return [float(s) for s in reranker.rerank(str(query), cleaned)]


def _siliconflow_config() -> tuple[str, str]:
    api_key = os.getenv("SILICONFLOW_API_KEY", "").strip()
    base_url = (
        os.getenv("SILICONFLOW_BASE_URL", DEFAULT_SILICONFLOW_BASE_URL)
        .strip()
        .rstrip("/")
    )
    return api_key, base_url


def clear_embed_caches() -> None:
    """清空内存中的向量化与重排 LRU 缓存(常用于无缓存冷启动延迟基准压测)。"""
    with _CACHE_LOCK:
        _EMBED_CACHE.clear()
        _RERANK_CACHE.clear()


def _get_loop_http_client(timeout: float):
    """返回绑定到当前活跃事件循环的长连接 Keep-Alive ''httpx.AsyncClient'' 实例。"""
    import httpx

    loop = asyncio.get_running_loop()
    lid = id(loop)
    entry = _HTTP_CLIENTS_BY_LOOP.get(lid)
    if entry is not None:
        cached_loop, client, cached_timeout = entry
        if (
            cached_loop is loop
            and not loop.is_closed()
            and not getattr(client, "is_closed", False)
            and abs(cached_timeout - timeout) < 1e-6
        ):
            return client
    for k in list(_HTTP_CLIENTS_BY_LOOP):
        c_loop, c_client, _ = _HTTP_CLIENTS_BY_LOOP[k]
        if c_loop is loop or c_loop.is_closed() or getattr(c_client, "is_closed", False):
            _HTTP_CLIENTS_BY_LOOP.pop(k, None)
            if c_loop is loop and not loop.is_closed() and not getattr(c_client, "is_closed", False):
                loop.create_task(c_client.aclose())
    client = httpx.AsyncClient(
        trust_env=False,
        timeout=timeout,
        limits=httpx.Limits(max_connections=32, max_keepalive_connections=16, keepalive_expiry=60.0),
    )
    _HTTP_CLIENTS_BY_LOOP[lid] = (loop, client, timeout)
    return client


async def aclose_embedder_http_clients() -> None:
    loop = asyncio.get_running_loop()
    for k in list(_HTTP_CLIENTS_BY_LOOP):
        c_loop, c_client, _ = _HTTP_CLIENTS_BY_LOOP.pop(k)
        if c_loop is loop and not getattr(c_client, "is_closed", True):
            await c_client.aclose()


async def _cloud_embed_texts(
    texts: Sequence[str], *, api_key: str, base_url: str
) -> list[list[float]]:
    model = (
        os.getenv("SILICONFLOW_EMBED_MODEL", DEFAULT_EMBED_MODEL).strip()
        or DEFAULT_EMBED_MODEL
    )
    timeout = float(os.getenv("SILICONFLOW_TIMEOUT_S", "2.0"))
    results: list[list[float] | None] = [None] * len(texts)
    missing_indices: list[int] = []
    missing_texts: list[str] = []
    with _CACHE_LOCK:
        for idx, text in enumerate(texts):
            hit = _EMBED_CACHE.get((model, text))
            if hit is not None:
                _EMBED_CACHE.move_to_end((model, text))
                results[idx] = hit
            else:
                missing_indices.append(idx)
                missing_texts.append(text)

    if missing_texts:
        client = _get_loop_http_client(timeout)
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }
        batch_size = 32
        fetched: list[list[float]] = []
        for start in range(0, len(missing_texts), batch_size):
            batch = missing_texts[start : start + batch_size]
            resp = await client.post(
                f"{base_url}/embeddings",
                headers=headers,
                json={"model": model, "input": batch, "encoding_format": "float"},
            )
            resp.raise_for_status()
            data = resp.json().get("data") or []
            ordered = sorted(data, key=lambda item: int(item.get("index", 0)))
            vecs = [[float(x) for x in (item.get("embedding") or [])] for item in ordered]
            if len(vecs) != len(batch) or any(len(v) != EMBED_DIMS for v in vecs):
                raise ValueError("Invalid embedding dimensions from SiliconFlow API")
            fetched.extend(vecs)

        with _CACHE_LOCK:
            for idx, txt, vec in zip(missing_indices, missing_texts, fetched):
                results[idx] = vec
                key = (model, txt)
                _EMBED_CACHE[key] = vec
                _EMBED_CACHE.move_to_end(key)
                if len(_EMBED_CACHE) > _EMBED_CACHE_MAX:
                    _EMBED_CACHE.popitem(last=False)

    return [r for r in results if r is not None]


async def _cloud_rerank_texts(
    query: str, texts: Sequence[str], *, api_key: str, base_url: str
) -> list[float]:
    model = (
        os.getenv("SILICONFLOW_RERANK_MODEL", DEFAULT_CLOUD_RERANK_MODEL).strip()
        or DEFAULT_CLOUD_RERANK_MODEL
    )
    timeout = float(os.getenv("SILICONFLOW_TIMEOUT_S", "2.0"))
    scores: list[float | None] = [None] * len(texts)
    missing_indices: list[int] = []
    missing_texts: list[str] = []
    q_str = str(query)
    with _CACHE_LOCK:
        for idx, doc in enumerate(texts):
            hit = _RERANK_CACHE.get((model, q_str, doc))
            if hit is not None:
                _RERANK_CACHE.move_to_end((model, q_str, doc))
                scores[idx] = hit
            else:
                missing_indices.append(idx)
                missing_texts.append(doc)

    if missing_texts:
        client = _get_loop_http_client(timeout)
        resp = await client.post(
            f"{base_url}/rerank",
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            json={
                "model": model,
                "query": q_str,
                "documents": missing_texts,
                "top_n": len(missing_texts),
                "return_documents": False,
            },
        )
        resp.raise_for_status()
        results = resp.json().get("results") or []
        fetched = [0.0] * len(missing_texts)
        for item in results:
            idx = int(item.get("index", -1))
            if 0 <= idx < len(fetched):
                fetched[idx] = float(item.get("relevance_score", 0.0))
        with _CACHE_LOCK:
            for orig_idx, doc, s_val in zip(missing_indices, missing_texts, fetched):
                scores[orig_idx] = s_val
                key = (model, q_str, doc)
                _RERANK_CACHE[key] = s_val
                _RERANK_CACHE.move_to_end(key)
                if len(_RERANK_CACHE) > _RERANK_CACHE_MAX:
                    _RERANK_CACHE.popitem(last=False)

    return [float(s if s is not None else 0.0) for s in scores]


async def arerank_texts(query: str, texts: Sequence[str]) -> list[float]:
    """异步对候选文本列表进行精排打分(优先 SiliconFlow 云端接口，失败或未配置时自动回退本地模型)。"""
    global _SILICONFLOW_FAIL_UNTIL
    cleaned = [str(t or "").strip() or " " for t in texts]
    if not cleaned:
        return []
    api_key, base_url = _siliconflow_config()
    if api_key and str(query or "").strip() and time.monotonic() >= _SILICONFLOW_FAIL_UNTIL:
        try:
            return await _cloud_rerank_texts(
                query, cleaned, api_key=api_key, base_url=base_url
            )
        except Exception as exc:
            _SILICONFLOW_FAIL_UNTIL = time.monotonic() + _SILICONFLOW_COOLDOWN_S
            logger.warning(
                "SiliconFlow rerank unavailable (cooldown {}s), falling back to local Cross-Encoder: {}",
                int(_SILICONFLOW_COOLDOWN_S),
                exc,
            )
    return await asyncio.to_thread(rerank_texts_sync, query, cleaned)


async def aembed_texts(texts: Sequence[str]) -> list[list[float]]:
    """异步将文本列表编码为向量(优先 SiliconFlow 云端接口，未显式允许时不静默冷拉 2.2GB 本地模型抢占主循环 GIL)。"""
    global _SILICONFLOW_FAIL_UNTIL
    cleaned = [str(t or "").strip() or " " for t in texts]
    if not cleaned:
        return []
    api_key, base_url = _siliconflow_config()
    if api_key:
        if time.monotonic() >= _SILICONFLOW_FAIL_UNTIL:
            try:
                return await _cloud_embed_texts(
                    cleaned, api_key=api_key, base_url=base_url
                )
            except Exception as exc:
                _SILICONFLOW_FAIL_UNTIL = time.monotonic() + _SILICONFLOW_COOLDOWN_S
                logger.warning(
                    "SiliconFlow embedding unavailable (cooldown {}s): {}",
                    int(_SILICONFLOW_COOLDOWN_S),
                    exc,
                )
        allow_local_fallback = os.getenv(
            "MOJING_EMBED_LOCAL_FALLBACK", "0"
        ).strip().lower() in ("1", "true", "yes")
        if _MODEL_INSTANCE is None and not allow_local_fallback:
            raise RuntimeError(
                "SiliconFlow embedding unavailable and local BGE-M3 fallback disabled"
            )
    return await asyncio.to_thread(embed_texts_sync, cleaned)


async def aembed_query(query: str) -> list[float]:
    """异步对单条查询文本生成稠密向量嵌入。"""
    vecs = await aembed_texts([query])
    return vecs[0] if vecs else [0.0] * EMBED_DIMS


def vector_literal(vec: Sequence[float]) -> str:
    """将浮点向量序列化为 PostgreSQL pgvector 扩展要求的字面量字符串格式。"""
    return "[" + ",".join(f"{float(v):.6f}" for v in vec) + "]"


def rrf_fuse(
    ranked_lists: Iterable[Sequence[str]],
    *,
    weights: Sequence[float] | None = None,
    k: int = 60,
) -> dict[str, float]:
    """跨多路排序 ID 列表执行倒数排名融合(Reciprocal Rank Fusion，RRF)。"""
    lists = list(ranked_lists)
    if weights is None:
        w_list = [1.0] * len(lists)
    else:
        w_list = list(weights)

    scores: dict[str, float] = {}
    for w, ranked_ids in zip(w_list, lists):
        for rank, item_id in enumerate(ranked_ids, start=1):
            scores[item_id] = scores.get(item_id, 0.0) + float(w) / float(k + rank)
    return scores
