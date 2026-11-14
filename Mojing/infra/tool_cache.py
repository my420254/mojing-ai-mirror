"""Enterprise Tool Result Idempotency Cache (`Mojing.infra.tool_cache`).

Key Format:
  `mojing:tool_cache:{tool_name}:{sha256(canonical_json_args)}`

Prevents slow external API calls, web scrapes, and complex DB queries
from dragging down the Agent ReAct loop on duplicate tool invocations.
"""

from __future__ import annotations

import hashlib
import json
import time
from typing import Any
from loguru import logger

from simpleclaw.core.messages import MediaRef
from simpleclaw.tools.base import ToolResult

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
    """Generate deterministic SHA-256 fingerprint for tool name, tenant scope, context, and parameters."""
    canonical_json = json.dumps(arguments or {}, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    norm_ctx = _normalize_cache_context(context)
    ctx_suffix = (
        f":ctx={json.dumps(norm_ctx, sort_keys=True, ensure_ascii=False, separators=(',', ':'))}"
        if norm_ctx
        else ""
    )
    scope_prefix = f"{tenant_key.strip()}:" if tenant_key and tenant_key.strip() else ""
    raw = f"{scope_prefix}{tool_name}:{canonical_json}{ctx_suffix}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _encode_cached_payload(content: str, media: list[Any] | None = None) -> str:
    if not media:
        return content
    serialized_media: list[dict[str, Any]] = []
    for item in media:
        if isinstance(item, MediaRef):
            serialized_media.append({
                "type": item.type,
                "url": item.url,
                "data": item.data,
                "mime_type": item.mime_type,
                "media_id": item.media_id,
                "source": item.source,
                "detail": item.detail,
            })
        elif isinstance(item, dict) and (item.get("url") or item.get("data")):
            serialized_media.append({
                "type": str(item.get("type") or item.get("media_type") or "image"),
                "url": item.get("url"),
                "data": item.get("data"),
                "mime_type": item.get("mime_type"),
                "media_id": item.get("media_id"),
                "source": item.get("source"),
                "detail": item.get("detail"),
            })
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
    """Redis-backed idempotency cache for expensive, read-only tool executions and write-state tracking."""

    def __init__(
        self,
        redis_client: Any = None,
        *,
        key_prefix: str = "mojing:tool_cache:",
        default_ttl_s: int = 300,  # 5 minutes
    ) -> None:
        self._redis = redis_client
        self._key_prefix = key_prefix
        self._default_ttl_s = default_ttl_s
        self._local_cache: dict[str, tuple[str, float]] = {}  # Fallback in-memory cache
        self._local_write_states: dict[str, tuple[dict[str, Any], float]] = {}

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
        scope_segment = f"{tenant_key.strip()}:" if tenant_key and tenant_key.strip() else ""
        return f"{self._key_prefix}{tool_name}:{scope_segment}{sig}"

    async def get_entry(
        self,
        tool_name: str,
        arguments: dict[str, Any],
        *,
        tenant_key: str | None = None,
        context: dict[str, Any] | None = None,
    ) -> tuple[str, list[MediaRef]] | None:
        """Fetch cached tool execution result (content, media), or None on miss."""
        key = self._make_key(tool_name, arguments, tenant_key=tenant_key, context=context)
        if self._redis is not None:
            try:
                cached = await self._redis.get(key)
                if cached is not None:
                    text = cached.decode("utf-8") if isinstance(cached, bytes) else str(cached)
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
        """Fetch cached tool execution result content, or None on miss."""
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
        """Store successful tool result content (and optional media) into Redis cache."""
        if not content:
            return
        ttl = max(5, int(ttl_s or self._default_ttl_s))
        key = self._make_key(tool_name, arguments, tenant_key=tenant_key, context=context)
        encoded = _encode_cached_payload(content, media=media)
        if self._redis is not None:
            try:
                await self._redis.set(key, encoded, ex=ttl)
                logger.debug("Tool cache STORED: tool={} ttl={}s", tool_name, ttl)
            except Exception as exc:
                logger.warning("Tool cache write failed to Redis: {}", exc)

    async def get_write_state(self, idempotency_key: str) -> dict[str, Any] | None:
        """Fetch distributed write-path idempotency state ('in_flight', 'uncertain_after_timeout', 'succeeded')."""
        now_mono = time.monotonic()
        expired = [k for k, (_, exp) in self._local_write_states.items() if exp <= now_mono]
        for k in expired:
            self._local_write_states.pop(k, None)

        redis_key = f"{self._key_prefix}write_idemp:{idempotency_key}"
        if self._redis is not None:
            try:
                raw = await self._redis.get(redis_key)
                if raw is not None:
                    text = raw.decode("utf-8") if isinstance(raw, bytes) else str(raw)
                    parsed = json.loads(text)
                    if isinstance(parsed, dict):
                        return parsed
            except Exception as exc:
                logger.warning("Tool write-idempotency read failed from Redis: {}", exc)

        local_entry = self._local_write_states.get(idempotency_key)
        if local_entry is not None:
            return dict(local_entry[0])
        return None

    async def claim_write_state(
        self,
        idempotency_key: str,
        state: dict[str, Any],
        *,
        ttl_s: int = 300,
    ) -> tuple[bool, dict[str, Any] | None]:
        """Atomically claim write-path idempotency state ('in_flight') via Redis SET NX EX."""
        ttl = max(5, int(ttl_s))
        now_mono = time.monotonic()
        expired = [k for k, (_, exp) in self._local_write_states.items() if exp <= now_mono]
        for k in expired:
            self._local_write_states.pop(k, None)

        redis_key = f"{self._key_prefix}write_idemp:{idempotency_key}"
        encoded = json.dumps(state, ensure_ascii=False, default=str, separators=(",", ":"))
        if self._redis is not None:
            try:
                try:
                    claimed = await self._redis.set(redis_key, encoded, nx=True, ex=ttl)
                except TypeError:
                    claimed = await self._redis.set(redis_key, encoded, ex=ttl)
                    claimed = True if claimed is not False else False
                if not claimed:
                    existing = await self.get_write_state(idempotency_key)
                    return False, existing or {"status": "in_flight"}
                self._local_write_states[idempotency_key] = (dict(state), now_mono + float(ttl))
                return True, None
            except Exception as exc:
                logger.error("Tool write-idempotency atomic claim failed in Redis: {}", exc)
                return False, {"status": "error", "error": "idempotency_ledger_unavailable", "detail": str(exc)}

        local_entry = self._local_write_states.get(idempotency_key)
        if local_entry is not None:
            return False, dict(local_entry[0])
        self._local_write_states[idempotency_key] = (dict(state), now_mono + float(ttl))
        return True, None

    async def set_write_state(
        self,
        idempotency_key: str,
        state: dict[str, Any],
        *,
        ttl_s: int = 300,
    ) -> None:
        """Persist distributed write-path idempotency state across pods."""
        ttl = max(5, int(ttl_s))
        self._local_write_states[idempotency_key] = (dict(state), time.monotonic() + float(ttl))
        redis_key = f"{self._key_prefix}write_idemp:{idempotency_key}"
        if self._redis is not None:
            try:
                await self._redis.set(
                    redis_key,
                    json.dumps(state, ensure_ascii=False, default=str, separators=(",", ":")),
                    ex=ttl,
                )
            except Exception as exc:
                logger.warning("Tool write-idempotency write failed to Redis: {}", exc)

    async def clear_write_state(self, idempotency_key: str) -> None:
        """Clear write-path idempotency state when a write fails deterministically before side effects."""
        self._local_write_states.pop(idempotency_key, None)
        redis_key = f"{self._key_prefix}write_idemp:{idempotency_key}"
        if self._redis is not None:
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
        """Actively invalidate tool cache entries upon data mutation (write/update)."""
        if self._redis is None:
            return 0
        try:
            if arguments is not None:
                key = self._make_key(tool_name, arguments, tenant_key=tenant_key)
                deleted = await self._redis.delete(key)
                logger.info("Tool cache invalidated single key: {}", key)
                return deleted
            else:
                scope_segment = f"{tenant_key.strip()}:" if tenant_key and tenant_key.strip() else ""
                pattern = f"{self._key_prefix}{tool_name}:{scope_segment}*"
                keys = []
                async for key in self._redis.scan_iter(match=pattern, count=100):
                    keys.append(key)
                if keys:
                    deleted = await self._redis.delete(*keys)
                    logger.info("Tool cache invalidated {} keys for tool {}", deleted, tool_name)
                    return deleted
        except Exception as exc:
            logger.warning("Tool cache invalidation failed: tool={} err={}", tool_name, exc)
        return 0
