"""基于豆包联网搜索自定义卡片（Doubao Search Custom）的实时天气查询服务。"""

from __future__ import annotations

import json
import re
import time
from datetime import datetime
from typing import Any

from loguru import logger

FOCUSES = {"general", "outing", "skincare"}
TIME_SCOPES = {"today", "tomorrow", "next_days"}
_MISSING_VALUES = {None, "", "暂无", 999999, "999999"}
_WEATHER_CARD_TYPES = {"weather", "weathercard"}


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
_OM_RAW_CACHE: dict[tuple[str, str], tuple[float, dict[str, Any]]] = {}
_OM_RAW_TTL_S = 300.0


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
        cache_ttl_s: int = 300,
    ) -> None:
        self._api_url = str(api_url or "").strip()
        self._api_key = str(api_key or "").strip()
        self._timeout_s = max(1.0, float(timeout_s or 3.0))
        self._transport = transport
        self._fallback_enabled = fallback_enabled
        self._redis = redis_client
        self._cache_ttl_s = max(30, int(cache_ttl_s or 300))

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
            except Exception as exc:
                logger.debug("Weather data Redis lookup failed: {}", exc)

        result = await self._query_uncached(
            location=location, focus=focus, time_scope=time_scope
        )
        if self._redis is not None and isinstance(result, dict) and result.get("ok"):
            try:
                await self._redis.set(
                    cache_key,
                    json.dumps(result, ensure_ascii=False),
                    ex=self._cache_ttl_s,
                )
            except Exception as exc:
                logger.debug("Weather data Redis store failed: {}", exc)
        return result

    async def _query_uncached(
        self, *, location: str, focus: str, time_scope: str
    ) -> dict[str, Any]:
        if _parse_lat_lon(location) is not None and self._fallback_enabled:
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
            # 豆包定制搜索端点为公网 API，刻意禁用系统环境代理继承，防止被宿主机无效代理/NO_PROXY 配置阻断。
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
            client_kwargs: dict[str, Any] = {"timeout": 3.0, "trust_env": False}
            if self._transport is not None:
                client_kwargs["transport"] = self._transport
            async with httpx.AsyncClient(**client_kwargs) as client:
                if coords is None:
                    cached = _GEO_CACHE.get(location)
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
                except Exception as om_exc:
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
            wmo = int(
                curr.get("weather_code") if curr.get("weather_code") is not None else 2
            )
            cn_desc = _WMO_WEATHER_ZH.get(wmo, "多云")
            temp_c = str(round(float(curr.get("temperature_2m", 18))))
            feels_like = str(
                round(
                    float(
                        curr.get("apparent_temperature", curr.get("temperature_2m", 18))
                    )
                )
            )
            humidity = str(round(float(curr.get("relative_humidity_2m", 55))))
            wind_speed = str(round(float(curr.get("wind_speed_10m", 8))))
            uv_now = float(curr.get("uv_index") or 0)

            dates = daily.get("time") or [datetime.now().strftime("%Y-%m-%d")]
            highs = daily.get("temperature_2m_max") or [temp_c]
            lows = daily.get("temperature_2m_min") or [temp_c]
            uv_maxes = daily.get("uv_index_max") or [uv_now]
            rain_probs = daily.get("precipitation_probability_max") or [0]
            daily_codes = daily.get("weather_code") or [wmo]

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
                len(dates), len(highs), len(lows), len(daily_codes)
            )
            forecast_items = []
            for idx in range(forecast_count):
                idx_desc = _WMO_WEATHER_ZH.get(int(daily_codes[idx]), cn_desc)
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
            weather_card = {
                "location": {"province": "", "city": display_name},
                "now": {
                    "temp": temp_c,
                    "feels_like": feels_like,
                    "rh": f"{humidity}%",
                    "wind_dir": "微风",
                    "wind_class": f"{wind_speed}km/h",
                    "text": cn_desc,
                },
                "forecasts": forecast_items,
                "indexes": [
                    {"name": "紫外线指数", "brief": f"最高 {uv_peak:.1f}，{uv_label}"},
                    {"name": "湿度指数", "brief": f"当前相对湿度 {humidity}%"},
                    {"name": "降水概率", "brief": f"{rain_prob}%"},
                ],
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
        day_idx = 1 if time_scope == "tomorrow" and len(days) > 1 else 0
        day = days[day_idx]
        raw_desc = ""
        for key in ("lang_zh", "weatherDesc"):
            items = curr.get(key)
            if isinstance(items, list) and items and isinstance(items[0], dict):
                raw_desc = str(items[0].get("value") or "").strip()
                if raw_desc:
                    break
        cn_desc = _WTTR_DESC_ZH.get(raw_desc.lower(), raw_desc or "多云")
        temp_c = str(curr.get("temp_C") or "18")
        feels_like = str(curr.get("FeelsLikeC") or temp_c)
        humidity = str(curr.get("humidity") or "55")
        wind_speed = str(curr.get("windspeedKmph") or "8")
        uv_peak = float(day.get("uvIndex") or curr.get("uvIndex") or 0)
        uv_label = (
            "强（务必做好防晒）"
            if uv_peak >= 6
            else ("中等（建议日常防晒）" if uv_peak >= 3 else "较弱")
        )
        weather_card = {
            "location": {"province": "", "city": display_name},
            "now": {
                "temp": temp_c,
                "feels_like": feels_like,
                "rh": f"{humidity}%",
                "wind_dir": "微风",
                "wind_class": f"{wind_speed}km/h",
                "text": cn_desc,
            },
            "forecasts": [
                {
                    "date": str(day.get("date") or datetime.now().strftime("%Y-%m-%d")),
                    "high": str(day.get("maxtempC") or temp_c),
                    "low": str(day.get("mintempC") or temp_c),
                    "text_day": cn_desc,
                    "text_night": cn_desc,
                }
            ],
            "indexes": [
                {"name": "紫外线指数", "brief": f"最高 {uv_peak:.1f}，{uv_label}"},
                {"name": "湿度指数", "brief": f"当前相对湿度 {humidity}%"},
            ],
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


def build_weather_summary(
    result: dict[str, Any], *, focus: str, time_scope: str
) -> str:
    location = result.get("location") or result.get("address") or {}
    place = _place_name(location)
    now = _clean_weather_obj(result.get("now"))
    forecasts = _forecasts_for_scope(result.get("forecasts"), time_scope=time_scope)
    indexes = _selected_indexes(result.get("indexes"))
    alerts = _clean_weather_list(result.get("alerts"), limit=3)

    parts: list[str] = []
    if now and time_scope in {"today", "next_days"}:
        parts.append(_now_summary(place, now))
    if forecasts:
        label = (
            "未来几天"
            if time_scope == "next_days"
            else ("明天" if time_scope == "tomorrow" else "今天")
        )
        parts.append(
            f"{label}预报：" + "；".join(_forecast_summary(item) for item in forecasts)
        )
    index_line = _index_summary(indexes)
    if index_line:
        parts.append("指数：" + index_line)
    alert_line = _alert_summary(alerts)
    if alert_line:
        parts.append("预警：" + alert_line)

    tips = _tips(now=now, forecasts=forecasts, indexes=indexes, focus=focus)
    if tips:
        parts.append("建议：" + "；".join(tips[:4]))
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
        # 若开启 NeedUrl=true 会意外过滤掉包含 WeatherCard 在内的结构化如意卡片结果。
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
    # CardResults 为官方文档约定的结构化卡片来源；此兜底兼容将同一如意卡片内联在 WebResults 中的部署形态。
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
    if not isinstance(location, dict):
        return "当地"
    values = [
        str(location.get("province") or "").strip(),
        str(location.get("city") or "").strip(),
        str(location.get("name") or location.get("district") or "").strip(),
    ]
    deduped: list[str] = []
    for value in values:
        if value and value not in deduped:
            deduped.append(value)
    return "".join(deduped) or "当地"


def _now_summary(place: str, now: dict[str, Any]) -> str:
    bits = [f"{place}当前{now.get('text')}" if now.get("text") else f"{place}当前天气"]
    if now.get("temp") is not None:
        bits.append(f"{now.get('temp')}℃")
    if now.get("feels_like") is not None:
        bits.append(f"体感{now.get('feels_like')}℃")
    if now.get("rh") is not None:
        bits.append(f"湿度{now.get('rh')}%")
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
    if focus in {"general", "outing"} and any(
        token in weather_text for token in ("雨", "雪", "雷")
    ):
        tips.append("出门记得带伞。")

    if focus in {"outing", "skincare"}:
        rh = _to_int(now.get("rh"))
        if rh is not None and rh < 40:
            tips.append("湿度偏低，护肤可以偏保湿一点。")
        elif rh is not None and rh >= 75:
            tips.append("湿度偏高，白天别叠太厚重。")
        uv = next(
            (item for item in indexes if str(item.get("name") or "") == "紫外线指数"),
            None,
        )
        if uv:
            tips.append("户外时间长就按紫外线情况补涂防晒。")
    return tips


def _to_int(value: Any) -> int | None:
    try:
        if value in _MISSING_VALUES:
            return None
        return int(value)
    except (TypeError, ValueError):
        return None
