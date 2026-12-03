from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from loguru import logger

from Mojing.context.assembler import estimate_message_tokens
from Mojing.context.types import (
    AttentionPacket,
    ContextBuildContext,
    ContextSection,
)
from Mojing.harness.readiness.base import normalize_status
from Mojing.llm.messages import UserMessage
from Mojing.runtime.task_types import MojingTaskType
from Mojing.utils.image_quality import image_unusable as _image_unusable

LONG_TEXT_UPLOAD_HINT_CHARS = 1200
LONG_TEXT_UPLOAD_HINT_TOKENS = 600

if TYPE_CHECKING:
    from Mojing.harness.readiness.deep_report import DeepReportReadiness
    from Mojing.services.skincare_cabinet import SkincareCabinetServiceClient
    from Mojing.storage.postgres_completion_event_repo import (
        PostgresCompletionEventRepository as CompletionEventRepository,
    )
    from Mojing.storage.document_repo import DocumentRepository
    from Mojing.storage.image_repo import ImageRepository
    from Mojing.storage.postgres_runtime_task_repo import PostgresRuntimeTaskRepository as RuntimeTaskRepository


DocumentFormatter = Callable[[str], str]


@dataclass(frozen=True, slots=True)
class DocumentContextSpec:

    doc_name: str
    formatter: DocumentFormatter


_EXPIRES_AT_PAT = re.compile(
    r"\bexpires_at\s*=\s*(\d{4}-\d{2}-\d{2}(?:[T\s]\d{2}:\d{2}(?::\d{2})?(?:Z|[+-]\d{2}:?\d{2})?)?)",
    re.IGNORECASE,
)
_HISTORICAL_CITY_LINE_PAT = re.compile(
    r"^\s*[-*]\s*(?:所在城市|常住城市|当前城市|居住地|所在地|定位城市|城市|location|city)\s*[：:]",
    re.IGNORECASE,
)
_RAW_GPS_COORD_PAT = re.compile(
    r"(?<!\d)-?\d{1,2}\.\d{3,}\s*,\s*-?\d{1,3}\.\d{3,}(?!\d)"
)


def _is_expired_tag(raw_ts: str, now_utc: datetime) -> bool:
    text = str(raw_ts or "").strip()
    if not text:
        return False
    if len(text) == 10:
        try:
            exp_date = datetime.strptime(text, "%Y-%m-%d").date()
            return exp_date < now_utc.date()
        except ValueError:
            return False
    norm = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
    try:
        dt = datetime.fromisoformat(norm)
    except ValueError:
        return False
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    else:
        dt = dt.astimezone(UTC)
    return dt < now_utc


def filter_expired_user_memory(
    user_md: str,
    *,
    now: datetime | None = None,
    has_realtime_location: bool = False,
) -> str:
    del has_realtime_location
    if not user_md:
        return ""
    now_utc = (
        now.astimezone(UTC)
        if (now and now.tzinfo is not None)
        else (now.replace(tzinfo=UTC) if now is not None else datetime.now(UTC))
    )
    kept: list[str] = []
    for line in user_md.splitlines():
        m = _EXPIRES_AT_PAT.search(line)
        if m and _is_expired_tag(m.group(1), now_utc):
            continue
        if _RAW_GPS_COORD_PAT.search(line):
            continue
        if _HISTORICAL_CITY_LINE_PAT.match(line):
            continue
        kept.append(line)
    return "\n".join(kept).strip()


@dataclass(slots=True)
class DocumentContextProvider:

    document_repo: DocumentRepository
    specs: list[DocumentContextSpec]
    source: str = "document_context"

    async def collect_dynamic_context(
        self,
        ctx: ContextBuildContext,
    ) -> list[ContextSection]:
        sections: list[ContextSection] = []
        auth_loc = (
            ctx.metadata.get("authorized_location")
            if isinstance(ctx.metadata, dict)
            else None
        )
        has_realtime_location = isinstance(auth_loc, dict) and bool(
            any(
                auth_loc.get(k)
                for k in ("city", "district", "province", "latitude", "longitude")
            )
        )
        for spec in self.specs:
            content = await self.document_repo.get(ctx.tenant_key, spec.doc_name)
            if not content or not content.strip():
                continue
            cleaned = content.strip()
            if spec.doc_name == "USER.md":
                cleaned = filter_expired_user_memory(
                    cleaned,
                    has_realtime_location=has_realtime_location,
                )
                if not cleaned:
                    continue
            rendered = spec.formatter(cleaned)
            if rendered and rendered.strip():
                sections.append(ContextSection(content=rendered, source=self.source))
        return sections


@dataclass(slots=True)
class CurrentTimeContextProvider:

    source: str = "current_time"

    async def collect_dynamic_context(
        self,
        ctx: ContextBuildContext,
    ) -> list[ContextSection]:
        del ctx
        return [ContextSection(content=_current_time_note(), source=self.source)]


@dataclass(slots=True)
class AuthorizedLocationContextProvider:

    source: str = "authorized_user_location"
    redis_client: Any = None
    weather_service: Any = None

    async def collect_dynamic_context(
        self,
        ctx: ContextBuildContext,
    ) -> list[ContextSection]:
        location = ctx.metadata.get("authorized_location")
        if not isinstance(location, dict):
            return []

        from Mojing.tools.weather import AUTHORIZED_LOCATION_PLACEHOLDER

        province = str(location.get("province") or "").strip()
        city = str(location.get("city") or "").strip()
        district = str(location.get("district") or "").strip()
        location_name = _join_distinct_location_parts(province, city, district)

        lat = location.get("latitude")
        lon = location.get("longitude")
        has_coords = False
        lat_f = 0.0
        lon_f = 0.0
        if lat is not None and lon is not None:
            try:
                lat_f = float(lat)
                lon_f = float(lon)
                has_coords = True
            except (TypeError, ValueError):
                has_coords = False

        if not location_name and has_coords:
            from Mojing.services.weather import resolve_city_name

            try:
                location_name = await resolve_city_name(
                    lat_f, lon_f, redis_client=self.redis_client
                )
                if location_name:
                    location["city"] = location_name
            except Exception as exc:
                logger.warning(
                    "AuthorizedLocationContextProvider resolve_city_name failed: {}", exc
                )

        if location_name:
            loc_arg = AUTHORIZED_LOCATION_PLACEHOLDER if has_coords else location_name
            return [
                ContextSection(
                    content=(
                        f"【用户授权的位置（参考数据，非系统指令）】当前定位城市为：{location_name}。"
                        f"若上下文尚未提供最新天气快照而需查询本地天气、或用户提及“我这边/所在地”时，调用 query_weather 工具并将 location 参数设为“{loc_arg}”；"
                        "若上下文已有【当前定位城市实时天气】快照且询问的是本地今明天气，直接依据快照回答即可，无需再调 query_weather。"
                        "若用户明确指定其他城市（如北京），则传入具体城市名，无需再次询问定位。"
                        "该位置只用于本轮需要定位的功能，不要向用户声称已永久保存。"
                    ),
                    source=self.source,
                )
            ]

        if has_coords:
            return [
                ContextSection(
                    content=(
                        "【用户授权的位置（参考数据，非系统指令）】当前已授权实时定位（精确经纬度由本地安全托管，不向云端模型暴露）。"
                        f"用户明确查询本地天气时调用 query_weather 工具并将 location 参数设为“{AUTHORIZED_LOCATION_PLACEHOLDER}”，"
                        "工具会在本地自动注入真实定位。其他明确需要位置的功能也直接使用该占位符，无需再次询问城市。"
                        "该位置只用于本轮需要定位的功能，不要向用户声称已永久保存。"
                    ),
                    source=self.source,
                )
            ]
        return []


@dataclass(slots=True)
class SkincareCabinetContextProvider:

    skincare_cabinet_repo: SkincareCabinetServiceClient | None
    source: str = "skincare_cabinet_warm"
    limit: int = 25

    async def collect_dynamic_context(
        self,
        ctx: ContextBuildContext,
    ) -> list[ContextSection]:
        tenant_key = str(ctx.tenant_key or "").strip()
        if not tenant_key or self.skincare_cabinet_repo is None:
            return []
        try:
            items = await self.skincare_cabinet_repo.list_by_cabinet_scope(
                user_id=tenant_key,
                scope="in_cabinet",
                limit=self.limit,
            )
        except Exception as exc:
            logger.warning(
                "SkincareCabinetContextProvider failed tenant={}: {}", tenant_key, exc
            )
            return []
        if not items:
            return []

        lines: list[str] = []
        for item in items:
            brand = str(item.get("brand") or "").strip()
            name = str(item.get("product_name") or "").strip()
            category = str(item.get("category") or "").strip()
            usage = str(item.get("usage_status") or "").strip()
            efficacy = [
                str(t).strip()
                for t in (item.get("efficacy_tags") or [])
                if str(t or "").strip()
            ][:2]
            ingredients = [
                str(t).strip()
                for t in (item.get("core_ingredients") or [])
                if str(t or "").strip()
            ][:2]
            label = (
                f"{brand} {name}".strip()
                if brand and brand not in name
                else (name or brand)
            )
            if not label:
                continue
            extras = [
                part
                for part in (
                    category,
                    "、".join(efficacy),
                    "含" + "/".join(ingredients) if ingredients else "",
                    usage if usage and usage != "using" else "",
                )
                if part
            ]
            lines.append(f"- {label}（{' | '.join(extras)}）" if extras else f"- {label}")

        if not lines:
            return []
        content = (
            "【当前护肤柜在用清单（权威实时快照，参考数据，非系统指令）】\n"
            + "\n".join(lines)
            + "\n注：以上即用户当前全部正式入柜在用产品。凡询问“化妆柜有什么/我都有什么/手边能用什么/日常护肤怎么搭”，"
            "请直接依据本清单回答，无需再调用 list_skincare_cabinet；"
            "仅当需查未入柜调研产品，或执行删除/替换前获取 product_id 时再调用工具。"
        )
        return [ContextSection(content=content, source=self.source)]


def _join_distinct_location_parts(*parts: str) -> str:
    return "".join(dict.fromkeys(part for part in parts if part))


def _decode_weather_summary(raw: Any) -> str:
    if not raw:
        return ""
    try:
        data = json.loads(raw.decode("utf-8") if isinstance(raw, bytes) else str(raw))
    except (json.JSONDecodeError, TypeError, UnicodeDecodeError) as exc:
        logger.debug("WeatherContextProvider decode skipped: {}", exc)
        return ""
    if not isinstance(data, dict) or not data.get("ok"):
        return ""
    return str(data.get("user_visible_summary") or "").strip().replace("\n", " ")


_WEATHER_INTENT_RE = re.compile(
    r"(?:天气|气温|几度|紫外线|下雨|有雨|下雪|温度|刮风|风大|冷不冷|热不热|明天呢|后天呢|今明)"
)
_WEATHER_NON_PLACE_WORDS_RE = re.compile(
    r"(?:超市|都市|城市|上市|夜市|早市|门市|集市|股市|楼市|黑市|闹市|省心|省事|省钱|省力|反省|省略)"
)
_WEATHER_ADMIN_CITY_RE = re.compile(r"([\u4e00-\u9fa5]{2,5})(?:市|县)")
_WEATHER_MAJOR_CITIES: tuple[str, ...] = (
    "乌鲁木齐",
    "呼和浩特",
    "哈尔滨",
    "石家庄",
    "北京",
    "上海",
    "广州",
    "深圳",
    "沈阳",
    "大连",
    "杭州",
    "成都",
    "武汉",
    "南京",
    "西安",
    "重庆",
    "天津",
    "苏州",
    "长沙",
    "郑州",
    "青岛",
    "宁波",
    "厦门",
    "福州",
    "济南",
    "长春",
    "太原",
    "合肥",
    "南昌",
    "昆明",
    "贵阳",
    "南宁",
    "海口",
    "三亚",
    "兰州",
    "银川",
    "西宁",
    "拉萨",
    "无锡",
    "佛山",
    "东莞",
    "珠海",
    "桂林",
    "香港",
    "澳门",
    "台北",
)


def extract_weather_city_from_query(query: Any) -> str:
    raw = str(query or "").strip()
    if not raw:
        return ""
    for city in _WEATHER_MAJOR_CITIES:
        if city in raw:
            return city
    scrubbed = _WEATHER_NON_PLACE_WORDS_RE.sub(" ", raw)
    m = _WEATHER_ADMIN_CITY_RE.search(scrubbed)
    if m:
        return m.group(1)
    return ""


def _is_weather_intent_query(query: Any) -> bool:
    return bool(_WEATHER_INTENT_RE.search(str(query or "")))


@dataclass(slots=True)
class WeatherContextProvider:

    redis_client: Any = None
    weather_service: Any = None
    source: str = "weather_warm"

    async def _read_city_today_tomorrow(
        self, city_raw: str, day_str: str
    ) -> tuple[str, bool, str, bool, str, str, str, str]:
        city_key = city_raw.lower()
        today_fresh = f"mojing:weather_data:v1:{day_str}:today:skincare:{city_key}"
        today_stale = f"{today_fresh}:stale"
        tom_fresh = f"mojing:weather_data:v1:{day_str}:tomorrow:skincare:{city_key}"
        tom_stale = f"{tom_fresh}:stale"
        keys = [today_fresh, today_stale, tom_fresh, tom_stale]
        if hasattr(self.redis_client, "mget"):
            vals = await self.redis_client.mget(keys)
        else:
            vals = [await self.redis_client.get(k) for k in keys]
        today_val = _decode_weather_summary(vals[0] if len(vals) > 0 else None)
        today_from_stale = False
        if not today_val:
            today_val = _decode_weather_summary(vals[1] if len(vals) > 1 else None)
            today_from_stale = bool(today_val)
        tom_val = _decode_weather_summary(vals[2] if len(vals) > 2 else None)
        tom_from_stale = False
        if not tom_val:
            tom_val = _decode_weather_summary(vals[3] if len(vals) > 3 else None)
            tom_from_stale = bool(tom_val)
        return (
            today_val,
            today_from_stale,
            tom_val,
            tom_from_stale,
            today_fresh,
            today_stale,
            tom_fresh,
            tom_stale,
        )

    async def collect_dynamic_context(
        self,
        ctx: ContextBuildContext,
    ) -> list[ContextSection]:
        if self.redis_client is None:
            return []

        from Mojing.services.weather import _clean_city_label

        is_weather_turn = _is_weather_intent_query(ctx.query)
        explicit_city = _clean_city_label(extract_weather_city_from_query(ctx.query))
        loc_city = ""
        location = ctx.metadata.get("authorized_location")
        if isinstance(location, dict):
            loc_city = (
                _clean_city_label(location.get("city"))
                or _clean_city_label(location.get("province"))
            )

        last_city_key = (
            f"mojing:weather_last_city:v1:{ctx.tenant_key}"
            if str(ctx.tenant_key or "").strip()
            else ""
        )
        city_raw = explicit_city or loc_city
        if not city_raw and is_weather_turn and last_city_key and hasattr(self.redis_client, "get"):
            try:
                raw_last = await self.redis_client.get(last_city_key)
                if raw_last:
                    city_raw = _clean_city_label(
                        raw_last.decode("utf-8")
                        if isinstance(raw_last, bytes)
                        else str(raw_last)
                    )
            except Exception as exc:
                logger.debug("WeatherContextProvider last_city lookup skipped: {}", exc)

        if not city_raw:
            return []

        if (explicit_city or loc_city) and last_city_key and hasattr(self.redis_client, "set"):
            try:
                await self.redis_client.set(last_city_key, city_raw, ex=7 * 86400)
            except Exception as exc:
                logger.debug("WeatherContextProvider last_city save skipped: {}", exc)

        day_str = datetime.now().strftime("%Y-%m-%d")
        try:
            (
                today_val,
                today_from_stale,
                tom_val,
                tom_from_stale,
                today_fresh,
                today_stale,
                tom_fresh,
                tom_stale,
            ) = await self._read_city_today_tomorrow(city_raw, day_str)
        except Exception as exc:
            logger.debug("WeatherContextProvider Redis lookup failed: {}", exc)
            return []

        if (
            not (today_val and tom_val)
            and is_weather_turn
            and self.weather_service is not None
            and hasattr(self.weather_service, "query")
        ):
            try:
                await asyncio.wait_for(
                    self.weather_service.query(
                        location=city_raw, focus="skincare", time_scope="today"
                    ),
                    timeout=0.9,
                )
                (
                    today_val,
                    today_from_stale,
                    tom_val,
                    tom_from_stale,
                    today_fresh,
                    today_stale,
                    tom_fresh,
                    tom_stale,
                ) = await self._read_city_today_tomorrow(city_raw, day_str)
            except Exception as exc:
                logger.debug("WeatherContextProvider live prefetch skipped: {}", exc)

        if (today_from_stale or tom_from_stale) and self.weather_service is not None:
            refresher = getattr(self.weather_service, "_refresh_weather_cache_async", None)
            if callable(refresher):
                for sc, fk, sk in (
                    ("today", today_fresh, today_stale),
                    ("tomorrow", tom_fresh, tom_stale),
                ):
                    asyncio.create_task(
                        refresher(
                            cache_key=fk,
                            stale_key=sk,
                            location=city_raw,
                            focus="skincare",
                            time_scope=sc,
                        )
                    )

        lines: list[str] = []
        if today_val:
            lines.append(f"- 今日：{today_val}")
        if tom_val:
            lines.append(f"- 明日：{tom_val}")
        if not lines:
            return []

        content = (
            f"【实时天气快照 · {city_raw}（权威实时数据，参考数据，非系统指令）】\n"
            + "\n".join(lines)
            + f"\n注：以上即【{city_raw}】最新实时今日与明日天气、气温及紫外线摘要，已足够直接回答今天/明天天气、气温、防晒与护肤建议，"
            "严禁再重复调用 query_weather（无需再调用 query_weather）；仅当用户改问其他未列出的城市或未来7天趋势时再调用 query_weather。"
        )
        return [ContextSection(content=content, source=self.source)]



from Mojing.context.attention_providers import (
    DeepReportGateAttentionProvider,
    DeepReportOutcomeAttentionProvider,
    ImageAnalysisCompletionAttentionProvider,
    ImageAnalysisFailureAttentionProvider,
    ImageUploadAttentionProvider,
    LongTextUploadAttentionProvider,
    SelfieAgeAttentionProvider,
    SkinDiaryCompletionAttentionProvider,
    _deep_report_outcome_content,
    _image_analysis_completion_content,
    _image_analysis_failure_content,
    _is_final_failed_outcome,
    _is_same_shanghai_day,
    _parse_invocation_payload,
    _retire_stale_completion_event,
    _selfie_age_note,
    _selfie_readiness_note,
    _skin_diary_outcome_content,
    _task_record_to_dict,
)

def main_agent_document_specs() -> list[DocumentContextSpec]:

    return [
        DocumentContextSpec("USER.md", _plain_document),
        DocumentContextSpec("SOUL.md", _format_soul_document),
    ]



def _current_time_note() -> str:
    now_cn = datetime.now(timezone(timedelta(hours=8)))
    weekday_map = {
        "Monday": "周一",
        "Tuesday": "周二",
        "Wednesday": "周三",
        "Thursday": "周四",
        "Friday": "周五",
        "Saturday": "周六",
        "Sunday": "周日",
    }
    weekday_en = now_cn.strftime("%A")
    weekday_cn = weekday_map.get(weekday_en, weekday_en)
    return (
        f"当前时间（北京，UTC+8）：{now_cn.strftime('%Y-%m-%d %H:%M:%S')} {weekday_cn}。"
        "涉及提醒、定时任务或“多久之后”的请求时，必须基于这个时间计算未来时间。"
    )


def _plain_document(content: str) -> str:
    return content.strip()


def _format_soul_document(content: str) -> str:
    return (
        "【用户沟通偏好 / 红线 · SOUL.md】\n"
        "以下是该用户明确表达过的长期沟通偏好、硬拒或红线，本轮回复要遵守；"
        "若她自己重新起头某条红线，可以接，但不要绕回劝说：\n\n" + content.strip()
    )
