from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import json
import os
import re
import time
from datetime import datetime
from typing import Any, AsyncIterator

from loguru import logger

from Mojing.infra.circuit_breaker import CircuitBreaker, CircuitBreakerOpenException

FOCUSES = {"general", "outing", "skincare"}
TIME_SCOPES = {"today", "tomorrow", "next_days"}
_MISSING_VALUES = {None, "", "暂无", 999999, "999999"}
class _BoundedCache(dict[str, Any]):
    """固定容量进程内缓存，防止长跑进程无界内存增长。"""

    def __init__(self, maxsize: int = 512) -> None:
        super().__init__()
        self._maxsize = max(16, int(maxsize))

    def __setitem__(self, key: str, value: Any) -> None:
        if key not in self and len(self) >= self._maxsize:
            self.pop(next(iter(self)), None)
        super().__setitem__(key, value)


_QWEATHER_TOKEN_CACHE: dict[str, tuple[float, str]] = _BoundedCache(64)
_QWEATHER_LOC_ID_CACHE: dict[str, tuple[str, str]] = _BoundedCache(512)
_REV_GEO_CACHE: dict[str, tuple[float, str]] = _BoundedCache(512)
_REV_GEO_TTL_S = 86400.0
_QWEATHER_HTTP_CLIENTS: dict[int, tuple[Any, Any]] = {}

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


def _clean_city_label(raw: Any) -> str:
    txt = str(raw or "").strip()
    if not txt or _parse_lat_lon(txt) is not None:
        return ""
    if len(txt) > 2 and txt.endswith("市"):
        return txt[:-1]
    return txt


def resolve_static_qweather_location_id(raw_location: Any) -> tuple[str, str] | None:
    cleaned = _clean_city_label(raw_location)
    if not cleaned:
        return None
    loc_id = _STATIC_QWEATHER_CITY_IDS.get(cleaned)
    if loc_id:
        return loc_id, cleaned
    return None


def _build_qweather_jwt() -> tuple[str, str]:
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


def _get_qweather_http_client(timeout_s: float = 4.0) -> Any:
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
        timeout=timeout_s,
        trust_env=False,
        limits=httpx.Limits(
            max_connections=16, max_keepalive_connections=8, keepalive_expiry=60.0
        ),
    )
    _QWEATHER_HTTP_CLIENTS[lid] = (loop, client)
    return client


@asynccontextmanager
async def _borrow_qweather_client(
    *, timeout_s: float = 4.0, transport: Any | None = None
) -> AsyncIterator[Any]:
    if transport is not None:
        import httpx

        async with httpx.AsyncClient(
            timeout=timeout_s, trust_env=False, transport=transport
        ) as custom_client:
            yield custom_client
        return
    yield _get_qweather_http_client(timeout_s=timeout_s)


async def aclose_qweather_http_clients() -> None:
    loop = asyncio.get_running_loop()
    for k in list(_QWEATHER_HTTP_CLIENTS):
        c_loop, c_client = _QWEATHER_HTTP_CLIENTS.pop(k)
        if c_loop is loop and not getattr(c_client, "is_closed", True):
            await c_client.aclose()


async def _reverse_geocode_city(
    lat: float, lon: float, *, redis_client: Any = None, transport: Any | None = None
) -> str:
    bucket = f"{lat:.2f},{lon:.2f}"
    now_mono = time.monotonic()
    mem_hit = _REV_GEO_CACHE.get(bucket)
    if mem_hit is not None and mem_hit[0] > now_mono:
        return mem_hit[1]

    redis_key = f"mojing:revgeo:v1:{bucket}"
    if redis_client is not None and hasattr(redis_client, "get"):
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
            async with _borrow_qweather_client(transport=transport) as geo_client:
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
                    if redis_client is not None and hasattr(redis_client, "set"):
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
    return await _reverse_geocode_city(lat, lon, redis_client=redis_client)


class QWeatherService:
    """单一权威和风天气直连服务（JWT + 7日多窗口 Redis 缓存 + :stale 容灾 + 熔断保护）。"""

    def __init__(
        self,
        *,
        timeout_s: float = 4.0,
        transport: Any | None = None,
        redis_client: Any | None = None,
        cache_ttl_s: int = 1800,
    ) -> None:
        self._timeout_s = max(1.0, float(timeout_s or 4.0))
        self._transport = transport
        self._redis = redis_client
        self._cache_ttl_s = max(30, int(cache_ttl_s or 1800))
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

        lookup_key = (_clean_city_label(location) or location).lower()
        day_str = datetime.now().strftime("%Y-%m-%d")
        cache_key = f"mojing:weather_data:v1:{day_str}:{time_scope}:{focus}:{lookup_key}"
        stale_key = f"{cache_key}:stale"
        if self._redis is not None and hasattr(self._redis, "get"):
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
                (result or {}).get("status")
                or (result or {}).get("error_code")
                or (result or {}).get("error")
                or ""
            )
            if err_code in {"weather_unavailable", "weather_error", "weather_incomplete"}:
                await self._breaker.record_failure(is_half_open_probe)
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
        del cache_key, stale_key
        try:
            await self._query_uncached(
                location=location, focus=focus, time_scope=time_scope
            )
        except Exception as exc:
            logger.debug("Weather data SWR background refresh failed: {}", exc)

    async def _query_uncached(
        self, *, location: str, focus: str, time_scope: str
    ) -> dict[str, Any]:
        api_host, token = _build_qweather_jwt()
        if not (api_host and token):
            return _failure_payload(
                "missing_api_key",
                "和风天气凭证未配置完整。",
                "天气服务暂未配置就绪，请自然告知用户这次暂时无法查询实时天气，不要编造温度。",
            )

        headers = {"Authorization": f"Bearer {token}"}
        norm_loc = location.strip()
        cached_loc = _QWEATHER_LOC_ID_CACHE.get(norm_loc) or resolve_static_qweather_location_id(
            norm_loc
        )
        redis_loc_key = (
            f"mojing:qweather:loc_id:v1:{_clean_city_label(norm_loc) or norm_loc.lower()}"
        )
        if cached_loc is None and self._redis is not None and hasattr(self._redis, "get"):
            try:
                raw_loc_entry = await self._redis.get(redis_loc_key)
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

        try:
            async with _borrow_qweather_client(
                timeout_s=self._timeout_s, transport=self._transport
            ) as client:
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
                        return _failure_payload(
                            "weather_unavailable",
                            f"城市地理编码查询失败（HTTP {geo_resp.status_code}）。",
                            "实时天气服务暂时不可用，请自然告知用户稍后再试，不要编造气温。",
                        )
                    geo_data = geo_resp.json() or {}
                    locs = geo_data.get("location") or []
                    if str(geo_data.get("code") or "") != "200" or not locs:
                        return _failure_payload(
                            "location_not_found",
                            f"未找到地区“{norm_loc}”。",
                            "没有查到该地区，请让用户确认城市或区县名称。",
                        )
                    loc0 = locs[0] if isinstance(locs[0], dict) else {}
                    loc_id = str(loc0.get("id") or "").strip()
                    display_name = (
                        _clean_city_label(loc0.get("name"))
                        or _clean_city_label(loc0.get("adm2"))
                        or norm_loc
                    )
                    if not loc_id:
                        return _failure_payload(
                            "location_not_found",
                            f"未找到地区“{norm_loc}”的有效城市编码。",
                            "没有查到该地区，请让用户确认城市或区县名称。",
                        )
                    _QWEATHER_LOC_ID_CACHE[norm_loc] = (loc_id, display_name)
                    if display_name:
                        _QWEATHER_LOC_ID_CACHE[display_name] = (loc_id, display_name)
                    if self._redis is not None and hasattr(self._redis, "set"):
                        try:
                            await self._redis.set(
                                redis_loc_key, f"{loc_id}|{display_name}", ex=30 * 86400
                            )
                        except Exception as exc:
                            logger.debug("QWeather Redis loc_id save skipped: {}", exc)

                now_resp, daily_resp, idx_resp = await asyncio.gather(
                    client.get(
                        f"{api_host}/v7/weather/now",
                        params={"location": loc_id, "lang": "zh"},
                        headers=headers,
                    ),
                    client.get(
                        f"{api_host}/v7/weather/7d",
                        params={"location": loc_id, "lang": "zh"},
                        headers=headers,
                    ),
                    client.get(
                        f"{api_host}/v7/indices/1d",
                        params={"location": loc_id, "type": "5,3", "lang": "zh"},
                        headers=headers,
                    ),
                    return_exceptions=True,
                )
        except Exception as exc:
            logger.warning("QWeather HTTP request failed: {}: {}", type(exc).__name__, exc)
            return _failure_payload(
                "weather_unavailable",
                f"无法连接实时天气服务（{type(exc).__name__}）。",
                "暂时没有连上实时天气服务，请自然告知用户稍后再试，不要编造气温或天气数据。",
            )

        if isinstance(now_resp, Exception) or isinstance(daily_resp, Exception):
            return _failure_payload(
                "weather_unavailable",
                "实时天气接口请求异常。",
                "暂时没有连上实时天气服务，请自然告知用户稍后再试，不要编造气温或天气数据。",
            )

        now_json = now_resp.json() if now_resp.status_code == 200 else {}
        daily_json = daily_resp.json() if daily_resp.status_code == 200 else {}
        if (
            str(now_json.get("code") or "") != "200"
            and str(daily_json.get("code") or "") != "200"
        ):
            return _failure_payload(
                "weather_unavailable",
                "权威天气接口返回状态异常。",
                "暂时没有拿到可靠的实时天气数据，请自然告知用户稍后再试，不要编造气温。",
            )

        qw_now = now_json.get("now") if isinstance(now_json.get("now"), dict) else {}
        now_block: dict[str, Any] = {}
        if qw_now.get("temp") not in _MISSING_VALUES:
            now_block["temp"] = str(qw_now["temp"])
        if qw_now.get("feelsLike") not in _MISSING_VALUES:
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

        if "temp" not in now_block and not forecast_items:
            return _failure_payload(
                "weather_incomplete",
                "天气接口未返回实时温度与预报。",
                "实时天气数据不完整，请让用户稍后重试，不要编造气温。",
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
        if (
            not any("紫外线" in str(it.get("name") or "") for it in indexes)
            and uv_from_daily is not None
        ):
            uv_label = "强" if uv_from_daily >= 6 else ("中等" if uv_from_daily >= 3 else "较弱")
            indexes.insert(
                0, {"name": "紫外线指数", "brief": f"最高 {uv_from_daily:.0f}，{uv_label}"}
            )

        weather_card = {
            "location": {"province": "", "city": display_name},
            "now": now_block,
            "forecasts": forecast_items,
            "indexes": indexes,
            "alerts": [],
        }

        day_str = datetime.now().strftime("%Y-%m-%d")
        key_aliases = {
            (_clean_city_label(norm_loc) or norm_loc).lower(),
            (_clean_city_label(display_name) or display_name).lower(),
        } - {""}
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
                    "message_focus": "基于 user_visible_summary 简短自然回答。",
                }

        if self._redis is not None and hasattr(self._redis, "set") and built_by_scope:
            for sc, sc_payload in built_by_scope.items():
                try:
                    raw_s = json.dumps(sc_payload, ensure_ascii=False)
                    for lk in key_aliases:
                        ck = f"mojing:weather_data:v1:{day_str}:{sc}:{focus}:{lk}"
                        await self._redis.set(ck, raw_s, ex=self._cache_ttl_s)
                        await self._redis.set(
                            f"{ck}:stale", raw_s, ex=max(self._cache_ttl_s, 86400)
                        )
                except Exception as exc:
                    logger.debug("QWeather multi-scope Redis store skipped: {}", exc)

        target = built_by_scope.get(time_scope)
        if target is None:
            return _failure_payload(
                "weather_incomplete",
                "天气摘要生成为空。",
                "实时天气数据不完整，请让用户稍后重试，不要编造气温。",
            )
        return target


def _failure_payload(status: str, error: str, message_focus: str) -> dict[str, Any]:
    return {
        "ok": False,
        "status": status,
        "error_code": status,
        "error": error,
        "message_focus": message_focus,
    }


def _normalize_enum(value: str, allowed: set[str], default: str) -> str:
    normalized = str(value or default).strip().lower()
    return normalized if normalized in allowed else default


def _clean_value(value: Any) -> Any | None:
    if value in _MISSING_VALUES:
        return None
    return value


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


def _selected_indexes(value: Any) -> list[dict[str, Any]]:
    indexes = _clean_weather_list(value, limit=12)
    wanted = {"紫外线指数", "穿衣指数", "运动指数", "雨伞指数"}
    return [item for item in indexes if str(item.get("name") or "").strip() in wanted][:4]


def _forecasts_for_scope(value: Any, *, time_scope: str) -> list[dict[str, Any]]:
    forecasts = _clean_weather_list(value, limit=7)
    if time_scope == "next_days":
        return forecasts[:4]
    if time_scope == "tomorrow":
        return forecasts[1:2] if len(forecasts) > 1 else forecasts[:1]
    return forecasts[:1]


def _place_name(location: Any) -> str:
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


def _uv_clause(indexes: list[dict[str, Any]]) -> tuple[str, float | None]:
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
    day = str(item.get("text_day") or "").strip()
    night = str(item.get("text_night") or "").strip()
    weather = day if day == night or not night else f"{day}转{night}"
    low = item.get("low")
    high = item.get("high")
    temp = f"{low}~{high}℃" if low is not None and high is not None else ""
    parts = [p for p in (weather, temp) if p]
    return "，".join(parts)


def _now_summary(place: str, now: dict[str, Any]) -> str:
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


def _tips(
    *,
    now: dict[str, Any],
    forecasts: list[dict[str, Any]],
    indexes: list[dict[str, Any]],
    focus: str,
    uv_num: float | None = None,
) -> list[str]:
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


def build_weather_summary(
    result: dict[str, Any], *, focus: str, time_scope: str
) -> str:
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
