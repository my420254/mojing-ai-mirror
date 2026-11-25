"""公网 IP 静默城市级解析服务（零弹窗天气定位兜底）。"""

from __future__ import annotations

import ipaddress
import json
from collections.abc import Awaitable, Callable
from typing import Any

import httpx
from loguru import logger

_IP_CITY_CACHE_TTL_S = 86400
_IP_CITY_CACHE_PREFIX = "mojing:ip_city:v1:"


def is_public_routable_ip(raw_ip: str) -> str | None:
    """校验并返回公网可路由 IP；内网/回环/保留/非法 IP 返回 None。"""
    text = str(raw_ip or "").strip()
    if not text:
        return None
    if "," in text:
        text = text.split(",", 1)[0].strip()
    try:
        addr = ipaddress.ip_address(text)
    except ValueError:
        return None
    if (
        addr.is_private
        or addr.is_loopback
        or addr.is_reserved
        or addr.is_link_local
        or addr.is_multicast
        or addr.is_unspecified
    ):
        return None
    return str(addr)


async def _default_fetch_ip_city(ip_addr: str) -> dict[str, str] | None:
    try:
        async with httpx.AsyncClient(timeout=1.0, trust_env=False) as client:
            resp = await client.get(
                f"http://ip-api.com/json/{ip_addr}",
                params={"lang": "zh-CN", "fields": "status,regionName,city"},
            )
        if resp.status_code != 200:
            return None
        data = resp.json() if resp.content else {}
        if not isinstance(data, dict) or data.get("status") != "success":
            return None
        city = str(data.get("city") or "").strip()
        province = str(data.get("regionName") or "").strip()
        if not city and not province:
            return None
        return {"province": province, "city": city or province}
    except Exception as exc:
        logger.debug("ip_geo lookup failed for {}: {}", ip_addr, exc)
        return None


async def resolve_ip_city_location(
    raw_ip: str,
    *,
    redis_client: Any | None = None,
    fetcher: Callable[[str], Awaitable[dict[str, str] | None]] | None = None,
) -> dict[str, str] | None:
    """仅对公网 IP 静默解析城市级位置，内网/代理/无法解析返回 None。"""
    clean_ip = is_public_routable_ip(raw_ip)
    if clean_ip is None:
        return None

    cache_key = f"{_IP_CITY_CACHE_PREFIX}{clean_ip}"
    if redis_client is not None:
        try:
            cached = await redis_client.get(cache_key)
            if cached:
                parsed = json.loads(cached)
                if isinstance(parsed, dict) and parsed.get("city"):
                    return {
                        "province": str(parsed.get("province") or ""),
                        "city": str(parsed.get("city") or ""),
                        "source": "ip_silent",
                    }
        except Exception as exc:
            logger.debug("ip_geo redis get skipped: {}", exc)

    fn = fetcher or _default_fetch_ip_city
    resolved = await fn(clean_ip)
    if not isinstance(resolved, dict):
        return None
    city = str(resolved.get("city") or "").strip()
    province = str(resolved.get("province") or "").strip()
    if not city:
        return None
    result = {"province": province, "city": city, "source": "ip_silent"}
    if redis_client is not None:
        try:
            await redis_client.set(
                cache_key,
                json.dumps({"province": province, "city": city}, ensure_ascii=False),
                ex=_IP_CITY_CACHE_TTL_S,
            )
        except Exception as exc:
            logger.debug("ip_geo redis set skipped: {}", exc)
    return result
