"""基于豆包联网搜索自定义卡片(Doubao Search Custom)的实时天气查询服务。"""

from __future__ import annotations

import asyncio
import json
import os
import re
import time
from datetime import datetime
from typing import Any

from loguru import logger

from Mojing.infra.circuit_breaker import CircuitBreaker, CircuitBreakerOpenException

FOCUSES = {"general", "outing", "skincare"}
TIME_SCOPES = {"today", "tomorrow", "next_days"}
_MISSING_VALUES = {None, "", "暂无", 999999, "999999"}
_WEATHER_CARD_TYPES = {"weather", "weathercard"}
_QWEATHER_TOKEN_CACHE: dict[str, tuple[float, str]] = {}


_WMO_WEATHER_ZH: dict[int, str] = {
    0: "晴",
    1: "大部晴朗",
    2: "多云",
    3: "阴",
    45: "有雾",
    48: "冻雾",
    51: "小毛毛雨",
    53: "中毛毛雨",
    55: "浓毛毛雨",
    56: "冻毛毛雨",
    57: "浓冻毛毛雨",
    61: "小雨",
    63: "中雨",
    65: "大雨",
    66: "小冻雨",
    67: "大冻雨",
    71: "小雪",
    73: "中雪",
    75: "大雪",
    77: "雪粒",
    80: "小阵雨",
    81: "中阵雨",
    82: "强阵雨",
    85: "小阵雪",
    86: "大阵雪",
    95: "雷阵雨",
    96: "雷阵雨伴冰雹",
    99: "强雷阵雨伴冰雹",
}
_GEO_CACHE: dict[str, tuple[float, float, str]] = {}
_REV_GEO_CACHE: dict[str, tuple[float, str]] = {}
_REV_GEO_TTL_S = 86400.0
_OM_RAW_CACHE: dict[tuple[str, str], tuple[float, dict[str, Any]]] = {}
_OM_RAW_TTL_S = 3600.0


def _clean_city_label(raw: Any) -> str:
    """规范化逆地理返回的城市标签，剔除坐标文本与末尾市字。

    入参说明:
        raw: 逆地理接口返回的原始城市字段值。

    返回值:
        清洗后的简短中文城市名，无效时返回空字符串。
    """
    txt = str(raw or "").strip()
    if not txt or _parse_lat_lon(txt) is not None:
        return ""
    if len(txt) > 2 and txt.endswith("市"):
        return txt[:-1]
    return txt


def _build_qweather_jwt() -> tuple[str, str]:
    """使用测试环境与 HotGo 统一的 QWeather Ed25519 私钥签发并缓存和风天气 JWT。"""
    api_host = os.getenv(
        "QWEATHER_API_HOST", "https://np4wcwp87w.yun.qweatherapi.com"
    ).strip().rstrip("/")
    key_id = os.getenv("QWEATHER_KEY_ID", "C7PT9HJPUD").strip()
    project_id = os.getenv("QWEATHER_PROJECT_ID", "35KX2PMRHM").strip()
    developer_id = os.getenv("QWEATHER_DEVELOPER_ID", "Q91954E2AD").strip()
    raw_priv = os.getenv(
        "QWEATHER_PRIVATE_KEY",
        "-----BEGIN PRIVATE KEY-----\nMC4CAQAwBQYDK2VwBCIEINqU1EZLn6Wha/1Mei84sfrwUV8j9Pqjq1QYsj1A+5JX\n-----END PRIVATE KEY-----",
    ).strip()
    priv_pem = raw_priv.replace("\\n", "\n")
    if not (api_host and key_id and project_id and developer_id and priv_pem):
        return "", ""
    cache_id = f"{key_id}|{project_id}|{developer_id}"
    now_ts = time.time()
    cached = _QWEATHER_TOKEN_CACHE.get(cache_id)
    if cached is not None and cached[0] > now_ts:
        return api_host, cached[1]
    import jwt

    iat = int(now_ts) - 30
    exp = iat + 900
    token = jwt.encode(
        {"iss": developer_id, "sub": project_id, "iat": iat, "exp": exp},
        priv_pem,
        algorithm="EdDSA",
        headers={"kid": key_id},
    )
    _QWEATHER_TOKEN_CACHE[cache_id] = (now_ts + 840.0, token)
    return api_host, token


_QWEATHER_LOC_ID_CACHE: dict[str, tuple[str, str]] = {}

_STATIC_QWEATHER_CITY_IDS: dict[str, str] = {
    "北京": "101010100",
    "上海": "101020100",
    "天津": "101030100",
    "重庆": "101040100",
    "哈尔滨": "101050101",
    "长春": "101060101",
    "沈阳": "101070101",
    "大连": "101070201",
    "呼和浩特": "101080101",
    "石家庄": "101090101",
    "太原": "101100101",
    "西安": "101110101",
    "济南": "101120101",
    "青岛": "101120201",
    "乌鲁木齐": "101130101",
    "拉萨": "101140101",
    "西宁": "101150101",
    "兰州": "101160101",
    "银川": "101170101",
    "郑州": "101180101",
    "南京": "101190101",
    "无锡": "101190201",
    "苏州": "101190401",
    "武汉": "101200101",
    "杭州": "101210101",
    "宁波": "101210401",
    "合肥": "101220101",
    "福州": "101230101",
    "厦门": "101230201",
    "南昌": "101240101",
    "长沙": "101250101",
    "贵阳": "101260101",
    "成都": "101270101",
    "广州": "101280101",
    "深圳": "101280601",
    "珠海": "101280701",
    "佛山": "101280800",
    "东莞": "101281601",
    "昆明": "101290101",
    "南宁": "101300101",
    "海口": "101310101",
    "三亚": "101310201",
}


def resolve_static_qweather_location_id(raw_location: Any) -> tuple[str, str] | None:
    """对高频省会、直辖市与重点城市执行 O(1) 静态 LocationID 映射，消除外网 geo/lookup 串行往返。"""
    cleaned = _clean_city_label(raw_location)
    if not cleaned:
        return None
    loc_id = _STATIC_QWEATHER_CITY_IDS.get(cleaned)
    if loc_id:
        return loc_id, cleaned
    return None


_QWEATHER_HTTP_CLIENTS: dict[int, tuple[Any, Any]] = {}


def _get_qweather_http_client() -> Any:
    import httpx

    loop = asyncio.get_running_loop()
    lid = id(loop)
    entry = _QWEATHER_HTTP_CLIENTS.get(lid)
    if entry is not None:
        cached_loop, client = entry
        if cached_loop is loop and not loop.is_closed() and not client.is_closed:
            return client
    for k in list(_QWEATHER_HTTP_CLIENTS):
        c_loop, c_client = _QWEATHER_HTTP_CLIENTS[k]
        if c_loop is loop or c_loop.is_closed() or c_client.is_closed:
            _QWEATHER_HTTP_CLIENTS.pop(k, None)
            if c_loop is loop and not loop.is_closed() and not c_client.is_closed:
                loop.create_task(c_client.aclose())
    client = httpx.AsyncClient(
        timeout=4.0,
        trust_env=False,
        limits=httpx.Limits(max_connections=16, max_keepalive_connections=8, keepalive_expiry=60.0),
    )
    _QWEATHER_HTTP_CLIENTS[lid] = (loop, client)
    return client


async def aclose_qweather_http_clients() -> None:
    loop = asyncio.get_running_loop()
    for k in list(_QWEATHER_HTTP_CLIENTS):
        c_loop, c_client = _QWEATHER_HTTP_CLIENTS.pop(k)
        if c_loop is loop and not getattr(c_client, "is_closed", True):
            await c_client.aclose()


async def _query_qweather_direct(
    *,
    location: str,
    focus: str,
    time_scope: str,
    redis_client: Any = None,
    cache_ttl_s: int = 1800,
) -> dict[str, Any] | None:
    """使用国内低延迟和风天气 API 并行查询实时与 7 日预报，并一次性预热今/明/未来三档 Redis 缓存。"""
    try:
        api_host, token = _build_qweather_jwt()
        if not (api_host and token):
            return None
        headers = {"Authorization": f"Bearer {token}"}
        norm_loc = location.strip()
        cached_loc = _QWEATHER_LOC_ID_CACHE.get(norm_loc) or resolve_static_qweather_location_id(norm_loc)
        redis_loc_key = f"mojing:qweather:loc_id:v1:{_clean_city_label(norm_loc) or norm_loc.lower()}"
        if cached_loc is None and redis_client is not None and hasattr(redis_client, "get"):
            try:
                raw_loc_entry = await redis_client.get(redis_loc_key)
                if raw_loc_entry:
                    decoded_loc = (
                        raw_loc_entry.decode("utf-8")
                        if isinstance(raw_loc_entry, bytes)
                        else str(raw_loc_entry)
                    )
                    if "|" in decoded_loc:
                        r_id, r_name = decoded_loc.split("|", 1)
                        if r_id.strip():
                            cached_loc = (r_id.strip(), r_name.strip() or norm_loc)
                            _QWEATHER_LOC_ID_CACHE[norm_loc] = cached_loc
            except Exception as exc:
                logger.debug("QWeather Redis loc_id lookup skipped: {}", exc)
        client = _get_qweather_http_client()
        if cached_loc is not None:
            loc_id, display_name = cached_loc
        else:
            coords = _parse_lat_lon(norm_loc)
            lookup_q = f"{coords[1]:.6f},{coords[0]:.6f}" if coords else norm_loc
            geo_resp = await client.get(
                f"{api_host}/geo/v2/city/lookup",
                params={"location": lookup_q, "range": "cn", "number": "1", "lang": "zh"},
                headers=headers,
            )
            if geo_resp.status_code != 200:
                return None
            geo_data = geo_resp.json() or {}
            locs = geo_data.get("location") or []
            if str(geo_data.get("code") or "") != "200" or not locs:
                return None
            loc0 = locs[0] if isinstance(locs[0], dict) else {}
            loc_id = str(loc0.get("id") or "").strip()
            display_name = (
                _clean_city_label(loc0.get("name"))
                or _clean_city_label(loc0.get("adm2"))
                or norm_loc
            )
            if not loc_id:
                return None
            _QWEATHER_LOC_ID_CACHE[norm_loc] = (loc_id, display_name)
            if display_name:
                _QWEATHER_LOC_ID_CACHE[display_name] = (loc_id, display_name)
            if redis_client is not None and hasattr(redis_client, "set"):
                try:
                    await redis_client.set(
                        redis_loc_key, f"{loc_id}|{display_name}", ex=30 * 86400
                    )
                except Exception as exc:
                    logger.debug("QWeather Redis loc_id save skipped: {}", exc)

        now_resp, daily_resp, idx_resp = await asyncio.gather(
            client.get(f"{api_host}/v7/weather/now", params={"location": loc_id, "lang": "zh"}, headers=headers),
            client.get(f"{api_host}/v7/weather/7d", params={"location": loc_id, "lang": "zh"}, headers=headers),
            client.get(
                f"{api_host}/v7/indices/1d",
                params={"location": loc_id, "type": "5,3", "lang": "zh"},
                headers=headers,
            ),
            return_exceptions=True,
        )
        if isinstance(now_resp, Exception) or isinstance(daily_resp, Exception):
            return None
        now_json = now_resp.json() if now_resp.status_code == 200 else {}
        daily_json = daily_resp.json() if daily_resp.status_code == 200 else {}
        if str(now_json.get("code") or "") != "200" and str(daily_json.get("code") or "") != "200":
            return None

        qw_now = now_json.get("now") if isinstance(now_json.get("now"), dict) else {}
        now_block: dict[str, Any] = {}
        if qw_now.get("temp") is not None:
            now_block["temp"] = str(qw_now["temp"])
        if qw_now.get("feelsLike") is not None:
            now_block["feels_like"] = str(qw_now["feelsLike"])
        if qw_now.get("text"):
            now_block["text"] = str(qw_now["text"])
        if qw_now.get("humidity"):
            now_block["rh"] = str(qw_now["humidity"])
        if qw_now.get("windDir"):
            now_block["wind_dir"] = str(qw_now["windDir"])
        if qw_now.get("windScale"):
            now_block["wind_class"] = f"{qw_now['windScale']}级"

        forecast_items: list[dict[str, Any]] = []
        uv_from_daily: float | None = None
        for i, day in enumerate(daily_json.get("daily") or []):
            if not isinstance(day, dict):
                continue
            if i == 0 and day.get("uvIndex") is not None:
                try:
                    uv_from_daily = float(day["uvIndex"])
                except (TypeError, ValueError):
                    uv_from_daily = None
            forecast_items.append(
                {
                    "date": str(day.get("fxDate") or ""),
                    "high": str(day.get("tempMax") or ""),
                    "low": str(day.get("tempMin") or ""),
                    "text_day": str(day.get("textDay") or ""),
                    "text_night": str(day.get("textNight") or day.get("textDay") or ""),
                }
            )

        indexes: list[dict[str, Any]] = []
        if not isinstance(idx_resp, Exception) and idx_resp.status_code == 200:
            for item in (idx_resp.json() or {}).get("daily") or []:
                if isinstance(item, dict) and item.get("name"):
                    indexes.append(
                        {
                            "name": str(item.get("name") or ""),
                            "brief": str(item.get("category") or item.get("text") or ""),
                        }
                    )
        if not any("紫外线" in str(it.get("name") or "") for it in indexes) and uv_from_daily is not None:
            uv_label = "强" if uv_from_daily >= 6 else ("中等" if uv_from_daily >= 3 else "较弱")
            indexes.insert(0, {"name": "紫外线指数", "brief": f"最高 {uv_from_daily:.0f}，{uv_label}"})

        weather_card = {
            "location": {"province": "", "city": display_name},
            "now": now_block,
            "forecasts": forecast_items,
            "indexes": indexes,
            "alerts": [],
        }
        if not any((now_block, forecast_items)):
            return None

        day_str = datetime.now().strftime("%Y-%m-%d")
        loc_lower = norm_loc.lower()
        built_by_scope: dict[str, dict[str, Any]] = {}
        for sc in ("today", "tomorrow", "next_days"):
            sc_summary = build_weather_summary(weather_card, focus=focus, time_scope=sc)
            if sc_summary:
                built_by_scope[sc] = {
                    "ok": True,
                    "action": "queried",
                    "provider": "qweather",
                    "location_query": display_name,
                    "time_scope": sc,
                    "user_visible_summary": sc_summary,
                    "message_focus": "这是实时查询到的真实天气数据，请基于 user_visible_summary 简短自然回答。",
                }

        if redis_client is not None and built_by_scope:
            for sc, sc_payload in built_by_scope.items():
                try:
                    raw_s = json.dumps(sc_payload, ensure_ascii=False)
                    for lk in {loc_lower, display_name.lower()}:
                        if not lk:
                            continue
                        ck = f"mojing:weather_data:v1:{day_str}:{sc}:{focus}:{lk}"
                        await redis_client.set(ck, raw_s, ex=cache_ttl_s)
                        await redis_client.set(f"{ck}:stale", raw_s, ex=max(cache_ttl_s, 86400))
                except Exception as exc:
                    logger.debug("QWeather multi-scope Redis store skipped: {}", exc)

        return built_by_scope.get(time_scope)
    except Exception as exc:
        logger.debug("QWeather direct lookup skipped, falling back: {}", exc)
        return None


async def _reverse_geocode_city(
    lat: float, lon: float, *, redis_client: Any = None
) -> str:
    """将经纬度坐标通过和风天气 `/geo/v2/city/lookup` 逆地理接口解析为中文城市名（与 HotGo location_resolver 对齐）。"""
    bucket = f"{lat:.2f},{lon:.2f}"
    now_mono = time.monotonic()
    mem_hit = _REV_GEO_CACHE.get(bucket)
    if mem_hit is not None and mem_hit[0] > now_mono:
        return mem_hit[1]

    redis_key = f"mojing:revgeo:v1:{bucket}"
    if redis_client is not None:
        try:
            cached = await redis_client.get(redis_key)
            if cached:
                city_str = (
                    cached.decode("utf-8") if isinstance(cached, bytes) else str(cached)
                ).strip()
                if city_str and _parse_lat_lon(city_str) is None:
                    _REV_GEO_CACHE[bucket] = (now_mono + _REV_GEO_TTL_S, city_str)
                    return city_str
        except Exception as exc:
            logger.debug("Reverse geocode Redis lookup skipped: {}", exc)

    try:
        api_host, token = _build_qweather_jwt()
        if api_host and token:
            geo_client = _get_qweather_http_client()
            resp = await geo_client.get(
                f"{api_host}/geo/v2/city/lookup",
                params={
                    "location": f"{lon:.6f},{lat:.6f}",
                    "range": "cn",
                    "number": "1",
                    "lang": "zh",
                },
                headers={"Authorization": f"Bearer {token}"},
            )
            resp.raise_for_status()
            payload = resp.json() or {}
            locations = payload.get("location") or []
            if str(payload.get("code") or "") == "200" and locations:
                loc0 = locations[0] if isinstance(locations[0], dict) else {}
                city = (
                    _clean_city_label(loc0.get("adm2"))
                    or _clean_city_label(loc0.get("name"))
                    or _clean_city_label(loc0.get("adm1"))
                )
                if city:
                    _REV_GEO_CACHE[bucket] = (time.monotonic() + _REV_GEO_TTL_S, city)
                    if redis_client is not None:
                        try:
                            await redis_client.set(redis_key, city, ex=int(_REV_GEO_TTL_S))
                        except Exception as exc:
                            logger.debug("Reverse geocode Redis store skipped: {}", exc)
                    return city
    except Exception as exc:
        logger.debug("QWeather reverse geocode failed for {}: {}", bucket, exc)
    return ""


async def resolve_city_name(
    lat: float, lon: float, *, redis_client: Any = None
) -> str:
    """将授权 GPS 经纬度解析为中文城市名，供上下文注入与天气工具复用。"""
    return await _reverse_geocode_city(lat, lon, redis_client=redis_client)


def _parse_lat_lon(location: str) -> tuple[float, float] | None:
    match = re.fullmatch(
        r"\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*", location or ""
    )
    if not match:
        return None
    lat, lon = float(match.group(1)), float(match.group(2))
    if -90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0:
        return lat, lon
    return None


class VolcengineWeatherSearchService:
    """调用豆包定制搜索获取实时天气卡片，并提取安全可用的温湿度与紫外线摘要。"""

    def __init__(
        self,
        *,
        api_url: str,
        api_key: str,
        timeout_s: float = 3.0,
        transport: Any | None = None,
        fallback_enabled: bool = False,
        redis_client: Any | None = None,
        cache_ttl_s: int = 3600,
    ) -> None:
        self._api_url = str(api_url or "").strip()
        self._api_key = str(api_key or "").strip()
        self._timeout_s = max(1.0, float(timeout_s or 3.0))
        self._transport = transport
        self._fallback_enabled = fallback_enabled
        self._redis = redis_client
        self._cache_ttl_s = max(30, int(cache_ttl_s or 3600))
        self._breaker = CircuitBreaker(
            name="weather_service",
            failure_threshold=3,
            recovery_timeout_s=30.0,
        )

    def set_redis_client(self, redis_client: Any | None) -> None:
        self._redis = redis_client

    async def query(
        self, *, location: str, focus: str = "general", time_scope: str = "today"
    ) -> dict[str, Any]:
        location = str(location or "").strip()
        focus = _normalize_enum(focus, FOCUSES, "general")
        time_scope = _normalize_enum(time_scope, TIME_SCOPES, "today")
        if not location:
            return _failure_payload(
                "missing_location", "缺少地区。", "先问用户在哪个城市或区县。"
            )

        cache_key = f"mojing:weather_data:v1:{datetime.now().strftime('%Y-%m-%d')}:{time_scope}:{focus}:{location.lower()}"
        stale_key = f"{cache_key}:stale"
        if self._redis is not None:
            try:
                raw = await self._redis.get(cache_key)
                if raw:
                    data = json.loads(
                        raw.decode("utf-8") if isinstance(raw, bytes) else str(raw)
                    )
                    if isinstance(data, dict) and data.get("ok"):
                        logger.info("Weather data Redis HIT: key={}", cache_key)
                        return data
                stale_raw = await self._redis.get(stale_key)
                if stale_raw:
                    stale_data = json.loads(
                        stale_raw.decode("utf-8")
                        if isinstance(stale_raw, bytes)
                        else str(stale_raw)
                    )
                    if isinstance(stale_data, dict) and stale_data.get("ok"):
                        logger.info("Weather data Redis STALE-HIT (SWR): key={}", stale_key)
                        asyncio.create_task(
                            self._refresh_weather_cache_async(
                                cache_key=cache_key,
                                stale_key=stale_key,
                                location=location,
                                focus=focus,
                                time_scope=time_scope,
                            )
                        )
                        return stale_data
            except Exception as exc:
                logger.debug("Weather data Redis lookup failed: {}", exc)

        try:
            is_half_open_probe = await self._breaker.acquire_slot()
        except CircuitBreakerOpenException:
            return _failure_payload(
                "weather_circuit_open",
                "天气服务暂时维护中，请稍后再试。",
                "天气服务暂时不可用，请温和告知用户稍后再试，不要编造温度或天气数据。",
            )
        try:
            result = await self._query_uncached(
                location=location, focus=focus, time_scope=time_scope
            )
        except Exception as exc:
            await self._breaker.record_failure(is_half_open_probe)
            raise exc
        if isinstance(result, dict) and result.get("ok"):
            await self._breaker.record_success(is_half_open_probe)
        else:
            err_code = str(
                (result or {}).get("error_code")
                or (result or {}).get("error")
                or ""
            )
            if err_code in {"weather_unavailable", "weather_error", "weather_incomplete"}:
                await self._breaker.record_failure(is_half_open_probe)
        if self._redis is not None and isinstance(result, dict) and result.get("ok"):
            try:
                serialized = json.dumps(result, ensure_ascii=False)
                await self._redis.set(
                    cache_key,
                    serialized,
                    ex=self._cache_ttl_s,
                )
                await self._redis.set(
                    stale_key,
                    serialized,
                    ex=max(self._cache_ttl_s, 86400),
                )
            except Exception as exc:
                logger.debug("Weather data Redis store failed: {}", exc)
        return result

    async def _refresh_weather_cache_async(
        self,
        *,
        cache_key: str,
        stale_key: str,
        location: str,
        focus: str,
        time_scope: str,
    ) -> None:
        """Stale-While-Revalidate 后台静默刷新当日天气缓存，不阻塞主链路首字。"""
        try:
            result = await self._query_uncached(
                location=location, focus=focus, time_scope=time_scope
            )
            if self._redis is not None and isinstance(result, dict) and result.get("ok"):
                serialized = json.dumps(result, ensure_ascii=False)
                await self._redis.set(cache_key, serialized, ex=self._cache_ttl_s)
                await self._redis.set(
                    stale_key, serialized, ex=max(self._cache_ttl_s, 86400)
                )
        except Exception as exc:
            logger.debug("Weather data SWR background refresh failed: {}", exc)

    async def _query_uncached(
        self, *, location: str, focus: str, time_scope: str
    ) -> dict[str, Any]:
        coords = _parse_lat_lon(location)
        if coords is not None and self._api_key:
            resolved_city = await _reverse_geocode_city(
                coords[0], coords[1], redis_client=self._redis
            )
            if resolved_city:
                location = resolved_city
        elif coords is not None and self._fallback_enabled:
            return await self._query_fallback(
                location=location, focus=focus, time_scope=time_scope
            )
        if not self._api_key:
            if self._fallback_enabled:
                return await self._query_fallback(
                    location=location, focus=focus, time_scope=time_scope
                )
            return _failure_payload(
                "missing_api_key",
                "天气查询工具缺少 VOLCENGINE_SEARCH_API_KEY 配置。",
                "天气查询还没配置好。请自然告诉用户这次暂时查不了实时天气。",
            )

        if self._transport is None:
            qw_res = await _query_qweather_direct(
                location=location,
                focus=focus,
                time_scope=time_scope,
                redis_client=self._redis,
                cache_ttl_s=self._cache_ttl_s,
            )
            if qw_res is not None:
                return qw_res

        payload = await self._request(
            _build_search_request(location, time_scope=time_scope)
        )
        if not payload.get("ok", True):
            if self._fallback_enabled:
                return await self._query_fallback(
                    location=location, focus=focus, time_scope=time_scope
                )
            return payload

        metadata_error = _response_metadata_error(payload)
        if metadata_error:
            if self._fallback_enabled:
                return await self._query_fallback(
                    location=location, focus=focus, time_scope=time_scope
                )
            return _failure_payload(
                "weather_error",
                f"天气查询失败：{metadata_error}",
                "天气查询没有成功。请用自然口吻告诉用户，不要暴露技术细节。",
            )

        result = payload.get("Result")
        if not isinstance(result, dict):
            return await self._query_fallback(
                location=location, focus=focus, time_scope=time_scope
            )

        card = _find_weather_card(result)
        if card is None:
            return await self._query_fallback(
                location=location, focus=focus, time_scope=time_scope
            )

        weather = _normalize_weather_card(card)
        if not any((weather["now"], weather["forecasts"], weather["indexes"])):
            return await self._query_fallback(
                location=location, focus=focus, time_scope=time_scope
            )

        summary = build_weather_summary(weather, focus=focus, time_scope=time_scope)
        if not summary:
            return await self._query_fallback(
                location=location, focus=focus, time_scope=time_scope
            )

        return {
            "ok": True,
            "action": "queried",
            "provider": "volcengine_doubao_search_custom",
            "location_query": location,
            "time_scope": time_scope,
            "user_visible_summary": summary,
            "message_focus": (
                "天气查好了，基于 user_visible_summary 简短回答。"
                "下雨就提醒带伞；天气炎热或紫外线强时提醒防晒。"
                "只有用户明确追问防晒产品、手边产品怎么用、或问护肤柜里有没有合适产品时，才调用护肤柜工具。"
                "不要因为查到天气就触发肌肤日记、深度报告，或把“今日护肤计划”改成护肤品收集流程。"
            ),
        }

    async def _request(self, request_payload: dict[str, Any]) -> dict[str, Any]:
        try:
            import httpx
        except ImportError:
            return _failure_payload(
                "dependency_missing",
                "天气查询工具缺少 httpx 依赖。",
                "天气查询工具缺少运行依赖。请告诉用户这次没查成。",
            )

        logger.info(
            "query_weather POST {} search_type={} query={}",
            self._api_url,
            request_payload.get("SearchType"),
            request_payload.get("Query"),
        )
        try:
            client_kwargs: dict[str, Any] = {
                "timeout": self._timeout_s,
                "trust_env": False,
            }
            if self._transport is not None:
                client_kwargs["transport"] = self._transport
            async with httpx.AsyncClient(**client_kwargs) as client:
                response = await client.post(
                    self._api_url,
                    headers={"Authorization": f"Bearer {self._api_key}"},
                    json=request_payload,
                )
                response.raise_for_status()
        except httpx.TimeoutException:
            return _failure_payload(
                "timeout", "天气查询请求超时。", "天气查询超时了，请让用户稍后再试。"
            )
        except httpx.HTTPStatusError as exc:
            return _failure_payload(
                "http_error",
                f"天气查询服务返回 HTTP {exc.response.status_code}。",
                "天气服务返回错误。请告诉用户这次没查成。",
            )
        except httpx.RequestError as exc:
            logger.warning("query_weather request failed: {}", exc)
            return _failure_payload(
                "request_error",
                "无法连接到天气查询服务。",
                "这次没连上天气查询服务。请自然告诉用户稍后再试。",
            )

        try:
            payload = response.json()
        except json.JSONDecodeError:
            return _failure_payload(
                "invalid_response",
                "天气查询服务响应不是有效 JSON。",
                "天气服务返回内容异常。请告诉用户这次没有确认查询成功。",
            )
        if not isinstance(payload, dict):
            return _failure_payload(
                "invalid_response",
                "天气查询服务响应不是对象。",
                "天气服务返回内容异常。请告诉用户这次没有确认查询成功。",
            )
        return payload

    async def _query_fallback(
        self, *, location: str, focus: str, time_scope: str
    ) -> dict[str, Any]:
        try:
            import httpx

            coords = _parse_lat_lon(location)
            display_name = location
            client_kwargs: dict[str, Any] = (
                {"timeout": 3.0, "trust_env": False}
                if self._transport is not None
                else {"timeout": 1.8, "trust_env": False}
            )
            if self._transport is not None:
                client_kwargs["transport"] = self._transport
            async with httpx.AsyncClient(**client_kwargs) as client:
                if coords is None:
                    norm_loc = location.rstrip("市") if len(location) > 2 else location
                    cached = _GEO_CACHE.get(location) or _GEO_CACHE.get(norm_loc)
                    if cached is not None:
                        lat, lon, display_name = cached
                    else:
                        geo_res = await client.get(
                            "https://geocoding-api.open-meteo.com/v1/search",
                            params={
                                "name": location,
                                "count": 10,
                                "language": "zh",
                                "format": "json",
                            },
                        )
                        geo_res.raise_for_status()
                        results = list((geo_res.json() or {}).get("results") or [])
                        has_cn = any(
                            str(r.get("country_code") or "").upper() == "CN"
                            for r in results
                        )
                        if not has_cn and not location.endswith(
                            ("市", "区", "县", "省", "盟", "州")
                        ):
                            city_res = await client.get(
                                "https://geocoding-api.open-meteo.com/v1/search",
                                params={
                                    "name": f"{location}市",
                                    "count": 5,
                                    "language": "zh",
                                    "format": "json",
                                },
                            )
                            if city_res.status_code == 200:
                                results.extend(
                                    (city_res.json() or {}).get("results") or []
                                )
                        if not results:
                            return _failure_payload(
                                "location_not_found",
                                f"未找到地区“{location}”。",
                                "没有查到这个地区的坐标，请让用户确认城市名称。",
                            )
                        _FEATURE_RANK = {"PPLC": 4, "PPLA": 3, "PPLA2": 2, "PPLA3": 1}
                        top = max(
                            results,
                            key=lambda item: (
                                1
                                if str(item.get("country_code") or "").upper() == "CN"
                                else 0,
                                _FEATURE_RANK.get(
                                    str(item.get("feature_code") or ""), 0
                                ),
                                int(item.get("population") or 0),
                            ),
                        )
                        lat = float(top["latitude"])
                        lon = float(top["longitude"])
                        display_name = str(top.get("name") or location)
                        _GEO_CACHE[location] = (lat, lon, display_name)
                else:
                    lat, lon = coords
                    display_name = "当地"

                rev_geo_task: asyncio.Task[str] | None = None
                if (
                    coords is not None
                    and self._transport is None
                    and display_name == "当地"
                ):
                    rev_geo_task = asyncio.create_task(
                        _reverse_geocode_city(lat, lon, redis_client=self._redis)
                    )

                try:
                    coord_key = f"{lat:.4f},{lon:.4f}"
                    day_key = datetime.now().strftime("%Y-%m-%d")
                    raw_mem_key = (day_key, coord_key)
                    data: dict[str, Any] | None = None
                    cached_pair = _OM_RAW_CACHE.get(raw_mem_key)
                    if cached_pair is not None and cached_pair[0] > time.monotonic():
                        data = cached_pair[1]
                    if data is None and self._redis is not None:
                        try:
                            raw_redis_key = f"mojing:weather_raw:v1:{day_key}:{coord_key}"
                            raw_cached = await self._redis.get(raw_redis_key)
                            if raw_cached:
                                parsed_raw = json.loads(
                                    raw_cached.decode("utf-8")
                                    if isinstance(raw_cached, bytes)
                                    else str(raw_cached)
                                )
                                if isinstance(parsed_raw, dict) and parsed_raw.get("daily"):
                                    data = parsed_raw
                                    _OM_RAW_CACHE[raw_mem_key] = (
                                        time.monotonic() + _OM_RAW_TTL_S,
                                        data,
                                    )
                        except Exception as exc:
                            logger.debug("Weather raw Redis lookup failed: {}", exc)

                    if data is None:
                        forecast_res = await client.get(
                            "https://api.open-meteo.com/v1/forecast",
                            params={
                                "latitude": f"{lat:.4f}",
                                "longitude": f"{lon:.4f}",
                                "current": "temperature_2m,relative_humidity_2m,apparent_temperature,weather_code,wind_speed_10m,uv_index",
                                "daily": "temperature_2m_max,temperature_2m_min,uv_index_max,precipitation_probability_max,weather_code",
                                "timezone": "Asia/Shanghai",
                                "forecast_days": 7,
                            },
                        )
                        forecast_res.raise_for_status()
                        data = forecast_res.json()
                        if isinstance(data, dict) and data.get("daily"):
                            _OM_RAW_CACHE[raw_mem_key] = (
                                time.monotonic() + _OM_RAW_TTL_S,
                                data,
                            )
                            if self._redis is not None:
                                try:
                                    await self._redis.set(
                                        f"mojing:weather_raw:v1:{day_key}:{coord_key}",
                                        json.dumps(data, ensure_ascii=False),
                                        ex=self._cache_ttl_s,
                                    )
                                except Exception as exc:
                                    logger.debug("Weather raw Redis store failed: {}", exc)
                    if rev_geo_task is not None:
                        resolved_city = await rev_geo_task
                        if resolved_city:
                            display_name = resolved_city
                except Exception as om_exc:
                    if rev_geo_task is not None:
                        try:
                            resolved_city = await rev_geo_task
                            if resolved_city:
                                display_name = resolved_city
                        except Exception as rev_exc:
                            logger.debug("Reverse geocode fallback skipped: {}", rev_exc)
                    logger.warning(
                        "open-meteo forecast failed, trying wttr.in: {}: {}",
                        type(om_exc).__name__,
                        om_exc,
                    )
                    wttr_res = await _query_wttr_fallback(
                        client,
                        lat=lat,
                        lon=lon,
                        display_name=display_name,
                        focus=focus,
                        time_scope=time_scope,
                    )
                    if wttr_res is not None:
                        return wttr_res
                    raise om_exc

            curr = data.get("current") or {}
            daily = data.get("daily") or {}
            raw_temp = curr.get("temperature_2m")
            if raw_temp is None:
                return _failure_payload(
                    "weather_incomplete",
                    "天气接口未返回实时温度。",
                    "实时天气数据不完整，请让用户稍后重试，不要编造气温。",
                )
            wmo_raw = curr.get("weather_code")
            wmo = int(wmo_raw) if wmo_raw is not None else None
            cn_desc = _WMO_WEATHER_ZH.get(wmo, "") if wmo is not None else ""
            temp_c = str(round(float(raw_temp)))
            raw_feels = curr.get("apparent_temperature")
            feels_like = (
                str(round(float(raw_feels))) if raw_feels is not None else temp_c
            )
            raw_humidity = curr.get("relative_humidity_2m")
            humidity = (
                str(round(float(raw_humidity))) if raw_humidity is not None else ""
            )
            raw_wind = curr.get("wind_speed_10m")
            wind_speed = str(round(float(raw_wind))) if raw_wind is not None else ""
            uv_now = float(curr.get("uv_index") or 0)

            dates = daily.get("time") or [datetime.now().strftime("%Y-%m-%d")]
            highs = daily.get("temperature_2m_max") or [temp_c]
            lows = daily.get("temperature_2m_min") or [temp_c]
            uv_maxes = daily.get("uv_index_max") or [uv_now]
            rain_probs = daily.get("precipitation_probability_max") or [0]
            daily_codes = daily.get("weather_code") or ([wmo] if wmo is not None else [])

            if time_scope == "next_days" and len(dates) > 2:
                day_idx = 2
            elif time_scope == "tomorrow" and len(dates) > 1:
                day_idx = 1
            else:
                day_idx = 0
            day_idx = min(day_idx, len(highs) - 1, len(lows) - 1, len(uv_maxes) - 1, len(rain_probs) - 1)
            uv_peak = float(uv_maxes[day_idx] or 0)
            rain_prob = int(rain_probs[day_idx] or 0)

            forecast_count = min(
                len(dates), len(highs), len(lows)
            )
            forecast_items = []
            for idx in range(forecast_count):
                code_val = daily_codes[idx] if idx < len(daily_codes) else None
                idx_desc = (
                    _WMO_WEATHER_ZH.get(int(code_val), cn_desc)
                    if code_val is not None
                    else cn_desc
                )
                forecast_items.append(
                    {
                        "date": str(dates[idx]),
                        "high": str(round(float(highs[idx]))),
                        "low": str(round(float(lows[idx]))),
                        "text_day": idx_desc,
                        "text_night": idx_desc,
                    }
                )

            uv_label = (
                "强（务必做好防晒）"
                if uv_peak >= 6
                else ("中等（建议日常防晒）" if uv_peak >= 3 else "较弱")
            )
            now_block: dict[str, Any] = {
                "temp": temp_c,
                "feels_like": feels_like,
                "text": cn_desc,
            }
            if humidity:
                now_block["rh"] = humidity
            if wind_speed:
                now_block["wind_class"] = f"{wind_speed}km/h"
            indexes = [
                {"name": "紫外线指数", "brief": f"最高 {uv_peak:.1f}，{uv_label}"},
                {"name": "降水概率", "brief": f"{rain_prob}%"},
            ]
            if humidity:
                indexes.insert(
                    1, {"name": "湿度指数", "brief": f"当前相对湿度 {humidity}%"}
                )
            weather_card = {
                "location": {"province": "", "city": display_name},
                "now": now_block,
                "forecasts": forecast_items,
                "indexes": indexes,
                "alerts": [],
            }
            summary = build_weather_summary(
                weather_card, focus=focus, time_scope=time_scope
            )
            if summary:
                return {
                    "ok": True,
                    "action": "queried",
                    "provider": "open_meteo",
                    "location_query": display_name,
                    "time_scope": time_scope,
                    "user_visible_summary": summary,
                    "message_focus": (
                        "这是实时查询到的真实天气数据，请基于 user_visible_summary 简短自然回答。"
                        "下雨或降水概率高时提醒带伞；紫外线中等或偏强时提醒防晒。"
                    ),
                }
        except Exception as exc:
            logger.warning(
                "open-meteo weather query failed: {}: {}", type(exc).__name__, exc
            )

        return _failure_payload(
            "weather_unavailable",
            "实时天气服务暂时不可用。",
            "暂时没有连上实时天气服务，请自然告诉用户稍后再试，不要编造气温或天气数据。",
        )


_WTTR_DESC_ZH: dict[str, str] = {
    "clear": "晴",
    "sunny": "晴",
    "partly cloudy": "多云",
    "cloudy": "阴",
    "overcast": "阴",
    "mist": "有雾",
    "fog": "有雾",
    "light rain": "小雨",
    "moderate rain": "中雨",
    "heavy rain": "大雨",
    "light drizzle": "小毛毛雨",
    "light sleet": "雨夹雪",
    "light snow": "小雪",
    "moderate snow": "中雪",
    "heavy snow": "大雪",
}


async def _query_wttr_fallback(
    client: Any,
    *,
    lat: float,
    lon: float,
    display_name: str,
    focus: str,
    time_scope: str,
) -> dict[str, Any] | None:
    try:
        res = await client.get(
            f"https://wttr.in/{lat:.4f},{lon:.4f}",
            params={"format": "j1", "lang": "zh"},
        )
        res.raise_for_status()
        payload = res.json()
        curr = (payload.get("current_condition") or [{}])[0]
        days = payload.get("weather") or [{}]
        if time_scope == "next_days" and len(days) > 2:
            day_idx = 2
        elif time_scope == "tomorrow" and len(days) > 1:
            day_idx = 1
        else:
            day_idx = 0
        day = days[day_idx]
        raw_desc = ""
        for key in ("lang_zh", "weatherDesc"):
            items = curr.get(key)
            if isinstance(items, list) and items and isinstance(items[0], dict):
                raw_desc = str(items[0].get("value") or "").strip()
                if raw_desc:
                    break
        raw_temp_c = curr.get("temp_C")
        if raw_temp_c is None or str(raw_temp_c).strip() == "":
            logger.warning("wttr.in payload missing temp_C, refusing to fabricate weather")
            return None
        cn_desc = _WTTR_DESC_ZH.get(raw_desc.lower(), raw_desc)
        temp_c = str(raw_temp_c).strip()
        feels_like = str(curr.get("FeelsLikeC") or temp_c).strip()
        humidity = str(curr.get("humidity") or "").strip()
        wind_speed = str(curr.get("windspeedKmph") or "").strip()
        uv_peak = float(day.get("uvIndex") or curr.get("uvIndex") or 0)
        uv_label = (
            "强（务必做好防晒）"
            if uv_peak >= 6
            else ("中等（建议日常防晒）" if uv_peak >= 3 else "较弱")
        )
        forecast_items: list[dict[str, Any]] = []
        for fc_day in days[:3]:
            fc_hourly = (fc_day.get("hourly") or [{}])[len(fc_day.get("hourly") or []) // 2] if fc_day.get("hourly") else {}
            fc_raw = ""
            for key in ("lang_zh", "weatherDesc"):
                items = fc_hourly.get(key)
                if isinstance(items, list) and items and isinstance(items[0], dict):
                    fc_raw = str(items[0].get("value") or "").strip()
                    if fc_raw:
                        break
            fc_desc = _WTTR_DESC_ZH.get(fc_raw.lower(), fc_raw or cn_desc)
            forecast_items.append(
                {
                    "date": str(fc_day.get("date") or datetime.now().strftime("%Y-%m-%d")),
                    "high": str(fc_day.get("maxtempC") or temp_c),
                    "low": str(fc_day.get("mintempC") or temp_c),
                    "text_day": fc_desc,
                    "text_night": fc_desc,
                }
            )
        wttr_now: dict[str, Any] = {
            "temp": temp_c,
            "feels_like": feels_like,
            "text": cn_desc,
        }
        if humidity:
            wttr_now["rh"] = humidity
        if wind_speed:
            wttr_now["wind_class"] = f"{wind_speed}km/h"
        wttr_indexes = [
            {"name": "紫外线指数", "brief": f"最高 {uv_peak:.1f}，{uv_label}"},
        ]
        if humidity:
            wttr_indexes.append(
                {"name": "湿度指数", "brief": f"当前相对湿度 {humidity}%"}
            )
        weather_card = {
            "location": {"province": "", "city": display_name},
            "now": wttr_now,
            "forecasts": forecast_items,
            "indexes": wttr_indexes,
            "alerts": [],
        }
        summary = build_weather_summary(
            weather_card, focus=focus, time_scope=time_scope
        )
        if not summary:
            return None
        return {
            "ok": True,
            "action": "queried",
            "provider": "wttr_in",
            "location_query": display_name,
            "time_scope": time_scope,
            "user_visible_summary": summary,
            "message_focus": (
                "这是实时查询到的真实天气数据，请基于 user_visible_summary 简短自然回答。"
                "下雨或降水概率高时提醒带伞；紫外线中等或偏强时提醒防晒。"
            ),
        }
    except Exception as exc:
        logger.warning(
            "wttr.in weather fallback failed: {}: {}", type(exc).__name__, exc
        )
        return None


def _uv_clause(indexes: list[dict[str, Any]]) -> tuple[str, float | None]:
    """从生活指数列表中提取紫外线强度描述与峰值数值。

    入参说明:
        indexes: 天气接口返回的生活指数条目列表。

    返回值:
        紫外线中文短句与峰值浮点数的二元组。
    """
    for item in indexes:
        if str(item.get("name") or "") != "紫外线指数":
            continue
        brief = str(item.get("brief") or "").strip()
        m = re.search(r"(\d+(?:\.\d+)?)", brief)
        uv_num = float(m.group(1)) if m else None
        if uv_num is not None:
            if uv_num >= 6.0:
                return f"紫外线偏强（最高{uv_num:.1f}）", uv_num
            if uv_num >= 3.0:
                return f"紫外线中等（最高{uv_num:.1f}）", uv_num
            return "紫外线偏弱", uv_num
        if brief:
            return f"紫外线{brief}", None
    return "", None


def _forecast_natural_clause(item: dict[str, Any]) -> str:
    """将单日天气预报对象组织为简短口语化的中文天气与温差短句。

    入参说明:
        item: 单日天气预报字典，含白天夜间天气与高低温。

    返回值:
        拼接后的自然中文短句。
    """
    day = str(item.get("text_day") or "").strip()
    night = str(item.get("text_night") or "").strip()
    weather = day if day == night or not night else f"{day}转{night}"
    low = item.get("low")
    high = item.get("high")
    temp = f"{low}~{high}℃" if low is not None and high is not None else ""
    parts = [p for p in (weather, temp) if p]
    return "，".join(parts)


def build_weather_summary(
    result: dict[str, Any], *, focus: str, time_scope: str
) -> str:
    """将结构化天气数据组织为自然口语化的中文天气回复与护肤贴士。"""
    location = result.get("location") or result.get("address") or {}
    place = _place_name(location)
    now = _clean_weather_obj(result.get("now"))
    forecasts = _forecasts_for_scope(result.get("forecasts"), time_scope=time_scope)
    indexes = _selected_indexes(result.get("indexes"))
    alerts = _clean_weather_list(result.get("alerts"), limit=3)

    uv_text, uv_num = _uv_clause(indexes)
    parts: list[str] = []

    if time_scope == "today":
        if now:
            parts.append(_now_summary(place, now))
        today_fc = forecasts[0] if forecasts else None
        today_clause = _forecast_natural_clause(today_fc) if today_fc else ""
        if today_clause and uv_text:
            parts.append(f"今天整体{today_clause}，{uv_text}。")
        elif today_clause:
            parts.append(f"今天整体{today_clause}。")
        elif uv_text:
            parts.append(f"今天{uv_text}。")
    elif time_scope == "tomorrow":
        tom_fc = forecasts[0] if forecasts else None
        tom_clause = _forecast_natural_clause(tom_fc) if tom_fc else ""
        if tom_clause and uv_text:
            parts.append(f"{place}明天预计{tom_clause}，{uv_text}。")
        elif tom_clause:
            parts.append(f"{place}明天预计{tom_clause}。")
        elif now:
            parts.append(_now_summary(place, now))
    else:
        if now:
            parts.append(_now_summary(place, now))
        if forecasts:
            parts.append(
                "未来几天预报：" + "；".join(_forecast_summary(item) for item in forecasts)
            )
        elif uv_text:
            parts.append(f"近期{uv_text}。")

    alert_line = _alert_summary(alerts)
    if alert_line:
        parts.append(f"气象提醒：{alert_line}。")

    tips = _tips(
        now=now,
        forecasts=forecasts,
        indexes=indexes,
        focus=focus,
        uv_num=uv_num,
    )
    if tips:
        parts.append("，".join(t.rstrip("。！") for t in tips[:3]) + "～")
    return "\n".join(part for part in parts if part)


def _build_search_request(location: str, *, time_scope: str) -> dict[str, Any]:
    suffix_by_scope = {
        "today": "今日天气",
        "tomorrow": "明日天气",
        "next_days": "未来7日天气",
    }
    return {
        "Query": f"{location}{suffix_by_scope[time_scope]}",
        "SearchType": "web",
        "Count": 10,
        "Filter": {"NeedContent": False},
    }


def _response_metadata_error(payload: dict[str, Any]) -> str:
    metadata = payload.get("ResponseMetadata")
    if not isinstance(metadata, dict):
        return ""
    error = metadata.get("Error")
    if not isinstance(error, dict):
        return ""
    code = str(error.get("Code") or error.get("CodeN") or "").strip()
    message = str(error.get("Message") or error.get("MessageCN") or "").strip()
    return " ".join(part for part in (code, message) if part)


def _find_weather_card(result: dict[str, Any]) -> dict[str, Any] | None:
    for source in _dict_items(result.get("CardResults")):
        card = _weather_card_from_source(source)
        if card is not None:
            return card
    for item in _dict_items(result.get("WebResults")):
        for source in (item, item.get("RuyiInfo")):
            if isinstance(source, dict):
                card = _weather_card_from_source(source)
                if card is not None:
                    return card
    return None


def _weather_card_from_source(source: dict[str, Any]) -> dict[str, Any] | None:
    card_type = str(source.get("CardType") or source.get("Type") or "").strip().lower()
    if card_type not in _WEATHER_CARD_TYPES:
        return None
    card = source.get("WeatherCard")
    return card if isinstance(card, dict) else None


def _normalize_weather_card(card: dict[str, Any]) -> dict[str, Any]:
    city = _clean_weather_obj(card.get("City"))
    condition = _clean_weather_obj(card.get("Condition"))
    aqi = _clean_weather_obj(card.get("Aqi"))
    now = _clean_weather_obj(
        {
            "temp": condition.get("Temp"),
            "feels_like": condition.get("RealFeelNum"),
            "rh": condition.get("Humidity"),
            "wind_dir": condition.get("WindDir"),
            "wind_class": _wind_level(condition.get("WindLevel")),
            "text": condition.get("Condition"),
            "aqi": aqi.get("Aqi"),
        }
    )
    forecasts = [
        _clean_weather_obj(
            {
                "date": item.get("PredictDate"),
                "high": item.get("TempHigh"),
                "low": item.get("TempLow"),
                "text_day": item.get("WeatherDay"),
                "text_night": item.get("WeatherNight"),
            }
        )
        for item in _dict_items(card.get("SevenForecastData"))
    ]
    return {
        "location": {
            "province": city.get("ParentNames") or city.get("SecondaryName"),
            "city": city.get("Name"),
        },
        "now": now,
        "forecasts": [item for item in forecasts if item],
        "indexes": _normalize_indexes(card.get("LiveIndex"), condition.get("Uvi")),
        "alerts": _normalize_alerts(card.get("LiveWeatherData")),
    }


def _normalize_indexes(value: Any, uvi: Any) -> list[dict[str, Any]]:
    indexes: list[dict[str, Any]] = []
    for item in _index_items(value):
        name = str(item.get("IndexType") or "").strip()
        brief = str(item.get("IndexLevelDesc") or item.get("IndexDesc") or "").strip()
        if name and brief:
            indexes.append({"name": name, "brief": brief})
    if _clean_value(uvi) is not None and not any(
        item.get("name") == "紫外线指数" for item in indexes
    ):
        indexes.append({"name": "紫外线指数", "brief": str(uvi)})
    return indexes


def _normalize_alerts(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, dict):
        return []
    return _clean_weather_list(value.get("alerts") or value.get("Alerts"), limit=3)


def _dict_items(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, dict)]


def _index_items(value: Any) -> list[dict[str, Any]]:
    if isinstance(value, list):
        return _dict_items(value)
    if not isinstance(value, dict):
        return []
    if "IndexType" in value or "IndexTypeID" in value:
        return [value]
    return [item for item in value.values() if isinstance(item, dict)]


def _wind_level(value: Any) -> str:
    text = str(value or "").strip()
    return "" if not text else (text if "级" in text else f"{text}级")


def _failure_payload(status: str, error: str, message_focus: str) -> dict[str, Any]:
    return {
        "ok": False,
        "status": status,
        "error": error,
        "message_focus": message_focus,
    }


def _normalize_enum(value: str, allowed: set[str], default: str) -> str:
    normalized = str(value or default).strip().lower()
    return normalized if normalized in allowed else default


def _clean_city(value: str) -> str:
    city = str(value or "").strip().strip("，,。；;、 ")
    if not city or any(token in city for token in ("天气", "护肤", "防晒", "产品")):
        return ""
    return city


def _clean_weather_obj(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        return {}
    return {
        str(k): cleaned
        for k, raw in value.items()
        if (cleaned := _clean_value(raw)) is not None
    }


def _clean_weather_list(value: Any, *, limit: int) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    out: list[dict[str, Any]] = []
    for item in value[: max(0, int(limit))]:
        cleaned = _clean_weather_obj(item)
        if cleaned:
            out.append(cleaned)
    return out


def _clean_value(value: Any) -> Any | None:
    if value in _MISSING_VALUES:
        return None
    return value


def _selected_indexes(value: Any) -> list[dict[str, Any]]:
    indexes = _clean_weather_list(value, limit=12)
    wanted = {"紫外线指数", "穿衣指数", "运动指数", "雨伞指数"}
    return [item for item in indexes if str(item.get("name") or "").strip() in wanted][
        :4
    ]


def _forecasts_for_scope(value: Any, *, time_scope: str) -> list[dict[str, Any]]:
    forecasts = _clean_weather_list(value, limit=7)
    if time_scope == "next_days":
        return forecasts[:4]
    if time_scope == "tomorrow":
        return forecasts[1:2] if len(forecasts) > 1 else forecasts[:1]
    return forecasts[:1]


def _place_name(location: Any) -> str:
    """提取自然可读的中文城市/地区名称，过滤经纬度坐标字符串。"""
    if not isinstance(location, dict):
        return "当地"
    values = [
        str(location.get("province") or "").strip(),
        str(location.get("city") or "").strip(),
        str(location.get("name") or location.get("district") or "").strip(),
    ]
    deduped: list[str] = []
    for value in values:
        if not value or _parse_lat_lon(value) is not None:
            continue
        cleaned = _clean_city_label(value) or value
        if cleaned and cleaned not in deduped:
            deduped.append(cleaned)
    return "".join(deduped) or "当地"


def _now_summary(place: str, now: dict[str, Any]) -> str:
    """将当前实时天气字段排版为自然中文陈述。"""
    text = str(now.get("text") or "").strip()
    bits = [f"{place}现在{text}" if text else f"{place}现在天气"]
    if now.get("temp") is not None:
        temp_part = f"气温{now.get('temp')}℃"
        feels = now.get("feels_like")
        if feels is not None and str(feels) != str(now.get("temp")):
            temp_part += f"（体感{feels}℃）"
        bits.append(temp_part)
    rh_val = str(now.get("rh") or "").rstrip("%").strip()
    if rh_val:
        bits.append(f"湿度{rh_val}%")
    wind = "".join(str(now.get(k) or "") for k in ("wind_dir", "wind_class")).strip()
    if wind:
        bits.append(wind)
    if now.get("aqi") is not None:
        bits.append(f"AQI {now.get('aqi')}")
    return "，".join(bits) + "。"


def _forecast_summary(item: dict[str, Any]) -> str:
    date = str(item.get("date") or "").strip()
    day = str(item.get("text_day") or "").strip()
    night = str(item.get("text_night") or "").strip()
    temp = ""
    if item.get("low") is not None and item.get("high") is not None:
        temp = f"{item.get('low')}~{item.get('high')}℃"
    weather = day if day == night or not night else f"{day}转{night}"
    return " ".join(part for part in (date, weather, temp) if part)


def _index_summary(indexes: list[dict[str, Any]]) -> str:
    lines: list[str] = []
    for item in indexes:
        name = str(item.get("name") or "").strip()
        brief = str(item.get("brief") or "").strip()
        if name and brief:
            lines.append(f"{name}{brief}")
    return "；".join(lines)


def _alert_summary(alerts: list[dict[str, Any]]) -> str:
    lines: list[str] = []
    for alert in alerts:
        title = str(alert.get("title") or "").strip()
        if title:
            lines.append(title)
            continue
        name = str(alert.get("alert_name") or alert.get("name") or "").strip()
        level = str(alert.get("alert_level") or alert.get("level") or "").strip()
        if name:
            lines.append(f"{name}{level}预警")
    return "；".join(lines)


def _tips(
    *,
    now: dict[str, Any],
    forecasts: list[dict[str, Any]],
    indexes: list[dict[str, Any]],
    focus: str,
    uv_num: float | None = None,
) -> list[str]:
    """根据降水、湿度与紫外线强弱生成口语化护肤与出行贴士。"""
    tips: list[str] = []
    weather_text = " ".join(
        str(value)
        for value in [
            now.get("text"),
            *(item.get("text_day") for item in forecasts),
            *(item.get("text_night") for item in forecasts),
        ]
        if value
    )
    if "雪" in weather_text:
        tips.append("有降雪气温低，出门记得多穿点带好伞")
    elif any(token in weather_text for token in ("雨", "雷")):
        tips.append("可能会下雨，出门记得随手带把伞")

    if focus in {"outing", "skincare"}:
        rh = _to_int(now.get("rh"))
        if rh is not None and rh < 40:
            tips.append("空气比较干燥，护肤可以偏保湿滋润一点")
        elif rh is not None and rh >= 75:
            tips.append("空气偏湿润，白天护肤质地别叠太厚重")
        effective_uv = uv_num
        if effective_uv is None:
            uv = next(
                (item for item in indexes if str(item.get("name") or "") == "紫外线指数"),
                None,
            )
            if uv is not None:
                m = re.search(r"(\d+(?:\.\d+)?)", str(uv.get("brief") or ""))
                if m:
                    effective_uv = float(m.group(1))
        if effective_uv is not None and effective_uv >= 3.0:
            tips.append("户外待得久的话记得按需补涂防晒")
    return tips


def _to_int(value: Any) -> int | None:
    try:
        if value in _MISSING_VALUES:
            return None
        cleaned = str(value).strip().rstrip("%").strip()
        if not cleaned:
            return None
        return int(float(cleaned))
    except (TypeError, ValueError):
        return None
