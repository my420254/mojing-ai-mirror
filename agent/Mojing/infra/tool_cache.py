"""企业级工具执行结果幂等缓存（``Mojing.infra.tool_cache``）。

键格式：
  ``mojing:tool_cache:{tool_name}:{sha256(canonical_json_args)}``

防止耗时的外部 HTTP API、网页抓取或复杂数据库查询因模型重复调用同类参数而拖慢 ReAct 循环。
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from loguru import logger

from Mojing.context.types import MediaRef

_CACHE_ENVELOPE_MARKER = "__mojing_tool_cache_v2__"


def _normalize_cache_context(context: dict[str, Any] | None) -> dict[str, Any]:
    if not context:
        return {}
    normalized: dict[str, Any] = {}
    for k in sorted(context.keys()):
        val = context[k]
        if val in (None, "", [], {}):
            continue
        if isinstance(val, (list, tuple)):
            normalized[k] = [str(item) for item in val if item not in (None, "")]
        else:
            normalized[k] = str(val).strip()
    return normalized


def compute_tool_call_hash(
    tool_name: str,
    arguments: dict[str, Any],
    *,
    tenant_key: str | None = None,
    context: dict[str, Any] | None = None,
) -> str:
    """针对工具名、租户作用域、上下文与规范化入参生成确定性 SHA-256 指纹摘要。"""
    args_for_hash = dict(arguments or {})
    if tool_name == "query_weather":
        args_for_hash = {
            "location": str(args_for_hash.get("location") or "").strip(),
            "time_scope": str(args_for_hash.get("time_scope") or "today").strip(),
        }
    canonical_json = json.dumps(
        args_for_hash, sort_keys=True, ensure_ascii=False, separators=(",", ":")
    )
    norm_ctx = _normalize_cache_context(context)
    ctx_suffix = (
        f":ctx={json.dumps(norm_ctx, sort_keys=True, ensure_ascii=False, separators=(',', ':'))}"
        if norm_ctx
        else ""
    )
    scope_prefix = f"{tenant_key.strip()}:" if tenant_key and tenant_key.strip() else ""
    raw = f"{scope_prefix}{tool_name}:{canonical_json}{ctx_suffix}".encode()
    return hashlib.sha256(raw).hexdigest()


def _encode_cached_payload(content: str, media: list[Any] | None = None) -> str:
    if not media:
        return content
    serialized_media: list[dict[str, Any]] = []
    for item in media:
        if isinstance(item, MediaRef):
            serialized_media.append(
                {
                    "type": item.type,
                    "url": item.url,
                    "data": item.data,
                    "mime_type": item.mime_type,
                    "media_id": item.media_id,
                    "source": item.source,
                    "detail": item.detail,
                }
            )
        elif isinstance(item, dict) and (item.get("url") or item.get("data")):
            serialized_media.append(
                {
                    "type": str(item.get("type") or item.get("media_type") or "image"),
                    "url": item.get("url"),
                    "data": item.get("data"),
                    "mime_type": item.get("mime_type"),
                    "media_id": item.get("media_id"),
                    "source": item.get("source"),
                    "detail": item.get("detail"),
                }
            )
        elif isinstance(item, str) and item.strip():
            serialized_media.append({"type": "image", "url": item.strip()})
    if not serialized_media:
        return content
    return json.dumps(
        {
            _CACHE_ENVELOPE_MARKER: True,
            "content": content,
            "media": serialized_media,
        },
        ensure_ascii=False,
        separators=(",", ":"),
    )


def _decode_cached_payload(raw_text: str) -> tuple[str, list[MediaRef]]:
    if raw_text.startswith("{") and _CACHE_ENVELOPE_MARKER in raw_text:
        try:
            parsed = json.loads(raw_text)
            if isinstance(parsed, dict) and parsed.get(_CACHE_ENVELOPE_MARKER) is True:
                content = str(parsed.get("content") or "")
                media_items = parsed.get("media") or []
                media_refs = [
                    MediaRef(
                        type=str(item.get("type") or item.get("media_type") or "image"),  # type: ignore[arg-type]
                        url=item.get("url"),
                        data=item.get("data"),
                        mime_type=item.get("mime_type"),
                        media_id=item.get("media_id"),
                        source=item.get("source"),
                        detail=item.get("detail"),
                    )
                    for item in media_items
                    if isinstance(item, dict) and (item.get("url") or item.get("data"))
                ]
                return content, media_refs
        except Exception as exc:
            logger.debug("decode cached tool envelope failed: {}", exc)
    return raw_text, []


class ToolResultCache:
    """基于 Redis 的高开销只读工具结果幂等缓存与写链路分布式幂等状态追踪器。"""

    def __init__(
        self,
        redis_client: Any = None,
        *,
        key_prefix: str = "mojing:tool_cache:",
        default_ttl_s: int = 300,  # 默认缓存有效期：5 分钟
    ) -> None:
        self._redis = redis_client
        self._key_prefix = key_prefix
        self._default_ttl_s = default_ttl_s

    def _make_key(
        self,
        tool_name: str,
        arguments: dict[str, Any],
        *,
        tenant_key: str | None = None,
        context: dict[str, Any] | None = None,
    ) -> str:
        sig = compute_tool_call_hash(
            tool_name,
            arguments,
            tenant_key=tenant_key,
            context=context,
        )
        scope_segment = (
            f"{tenant_key.strip()}:" if tenant_key and tenant_key.strip() else ""
        )
        return f"{self._key_prefix}{tool_name}:{scope_segment}{sig}"

    async def get_entry(
        self,
        tool_name: str,
        arguments: dict[str, Any],
        *,
        tenant_key: str | None = None,
        context: dict[str, Any] | None = None,
    ) -> tuple[str, list[MediaRef]] | None:
        """读取缓存的工具执行结果 ``(content, media)``；未命中时返回 ``None``。"""
        key = self._make_key(
            tool_name, arguments, tenant_key=tenant_key, context=context
        )
        if self._redis is not None:
            try:
                cached = await self._redis.get(key)
                if cached is not None:
                    text = (
                        cached.decode("utf-8")
                        if isinstance(cached, bytes)
                        else str(cached)
                    )
                    logger.info("Tool cache HIT: tool={} key={}", tool_name, key)
                    return _decode_cached_payload(text)
            except Exception as exc:
                logger.warning("Tool cache read failed from Redis: {}", exc)
        return None

    async def get(
        self,
        tool_name: str,
        arguments: dict[str, Any],
        *,
        tenant_key: str | None = None,
        context: dict[str, Any] | None = None,
    ) -> str | None:
        """读取缓存的工具执行文本内容 ``content``；未命中时返回 ``None``。"""
        entry = await self.get_entry(
            tool_name,
            arguments,
            tenant_key=tenant_key,
            context=context,
        )
        if entry is None:
            return None
        return entry[0]

    async def put(
        self,
        tool_name: str,
        arguments: dict[str, Any],
        content: str,
        *,
        ttl_s: int | None = None,
        tenant_key: str | None = None,
        context: dict[str, Any] | None = None,
        media: list[Any] | None = None,
    ) -> None:
        """将执行成功的工具响应正文及可选媒体列表写入 Redis 缓存。"""
        if not content:
            return
        ttl = max(5, int(ttl_s or self._default_ttl_s))
        key = self._make_key(
            tool_name, arguments, tenant_key=tenant_key, context=context
        )
        encoded = _encode_cached_payload(content, media=media)
        if self._redis is not None:
            try:
                await self._redis.set(key, encoded, ex=ttl)
                logger.debug("Tool cache STORED: tool={} ttl={}s", tool_name, ttl)
            except Exception as exc:
                logger.warning("Tool cache write failed to Redis: {}", exc)

    async def get_write_state(self, idempotency_key: str) -> dict[str, Any] | None:
        """查询分布式写路径幂等状态机当前阶段（``in_flight`` / ``uncertain_after_timeout`` / ``succeeded``）。"""
        if self._redis is None:
            return None
        redis_key = f"{self._key_prefix}write_idemp:{idempotency_key}"
        try:
            raw = await self._redis.get(redis_key)
            if raw is not None:
                text = raw.decode("utf-8") if isinstance(raw, bytes) else str(raw)
                parsed = json.loads(text)
                if isinstance(parsed, dict):
                    return parsed
        except Exception as exc:
            logger.warning("Tool write-idempotency read failed from Redis: {}", exc)
        return None

    async def claim_write_state(
        self,
        idempotency_key: str,
        state: dict[str, Any],
        *,
        ttl_s: int = 300,
    ) -> tuple[bool, dict[str, Any] | None]:
        """通过 Redis ``SET NX EX`` 原子抢占写路径 ``in_flight`` 执行权（异常时 Fail-Closed 拒绝放行）。"""
        if self._redis is None:
            logger.error("Tool write-idempotency unavailable: redis_client is None")
            return False, {
                "status": "error",
                "error": "idempotency_ledger_unavailable",
                "detail": "redis_client is None",
            }
        ttl = max(5, int(ttl_s))
        redis_key = f"{self._key_prefix}write_idemp:{idempotency_key}"
        encoded = json.dumps(
            state, ensure_ascii=False, default=str, separators=(",", ":")
        )
        try:
            try:
                claimed = await self._redis.set(redis_key, encoded, nx=True, ex=ttl)
            except TypeError:
                claimed = await self._redis.set(redis_key, encoded, ex=ttl)
                claimed = True if claimed is not False else False
            if not claimed:
                existing = await self.get_write_state(idempotency_key)
                return False, existing or {"status": "in_flight"}
            return True, None
        except Exception as exc:
            logger.error("Tool write-idempotency atomic claim failed in Redis: {}", exc)
            return False, {
                "status": "error",
                "error": "idempotency_ledger_unavailable",
                "detail": str(exc),
            }

    async def set_write_state(
        self,
        idempotency_key: str,
        state: dict[str, Any],
        *,
        ttl_s: int = 300,
    ) -> None:
        """跨实例持久化更新分布式写路径幂等终态结果。"""
        if self._redis is None:
            return
        ttl = max(5, int(ttl_s))
        redis_key = f"{self._key_prefix}write_idemp:{idempotency_key}"
        try:
            await self._redis.set(
                redis_key,
                json.dumps(
                    state, ensure_ascii=False, default=str, separators=(",", ":")
                ),
                ex=ttl,
            )
        except Exception as exc:
            logger.warning("Tool write-idempotency write failed to Redis: {}", exc)

    async def clear_write_state(self, idempotency_key: str) -> None:
        """当写操作在产生外部副作用前确定性失败时，清理对应的分布式幂等占位记录以允许重试。"""
        if self._redis is None:
            return
        redis_key = f"{self._key_prefix}write_idemp:{idempotency_key}"
        try:
            await self._redis.delete(redis_key)
        except Exception as exc:
            logger.warning("Tool write-idempotency delete failed in Redis: {}", exc)

    async def invalidate(
        self,
        tool_name: str,
        arguments: dict[str, Any] | None = None,
        *,
        tenant_key: str | None = None,
    ) -> int:
        """在数据发生写入或更新变更后，主动失效相关读工具缓存条目以保证一致性。"""
        if self._redis is None:
            return 0
        try:
            if arguments is not None:
                key = self._make_key(tool_name, arguments, tenant_key=tenant_key)
                deleted = await self._redis.delete(key)
                logger.info("Tool cache invalidated single key: {}", key)
                return deleted
            else:
                scope_segment = (
                    f"{tenant_key.strip()}:"
                    if tenant_key and tenant_key.strip()
                    else ""
                )
                pattern = f"{self._key_prefix}{tool_name}:{scope_segment}*"
                keys = []
                async for key in self._redis.scan_iter(match=pattern, count=100):
                    keys.append(key)
                if keys:
                    deleted = await self._redis.delete(*keys)
                    logger.info(
                        "Tool cache invalidated {} keys for tool {}", deleted, tool_name
                    )
                    return deleted
        except Exception as exc:
            logger.warning(
                "Tool cache invalidation failed: tool={} err={}", tool_name, exc
            )
        return 0
