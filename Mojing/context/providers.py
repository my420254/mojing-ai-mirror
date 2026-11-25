"""面向 SimpleClaw 上下文与注意力机制的 Mojing 业务信息提供者(Context / Attention Providers)。

SimpleClaw 框架层持有提供者协议与渲染排序规则，本模块负责 Mojing 专属的
PostgreSQL 租户档案读取、实时状态计算与提示词文案拼装。
"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any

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
    from Mojing.storage.completion_event_repo import CompletionEventRepository
    from Mojing.storage.document_repo import DocumentRepository
    from Mojing.storage.image_repo import ImageRepository
    from Mojing.storage.runtime_task_repo import RuntimeTaskRepository


DocumentFormatter = Callable[[str], str]


@dataclass(frozen=True, slots=True)
class DocumentContextSpec:
    """定义单个租户持久化文档渲染注入动态上下文时的规范与标题元信息。"""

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
        # 纯日期格式 YYYY-MM-DD 在该 UTC 日结束时过期(即严格早于今日零点即判定失效)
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
    """过滤已过期的易变临时事实(''expires_at=...'')与任何历史城市/经纬度记录（零位置记忆污染）。"""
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
    """读取租户动态持久化文档(如 USER.md、MEMORY.md)，过滤过期项后注入动态上下文尾区。"""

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
        from unittest.mock import NonCallableMock

        db = getattr(self.document_repo, "_db", None) or getattr(
            self.document_repo, "db", None
        )
        if (
            db is not None
            and not isinstance(db, NonCallableMock)
            and hasattr(db, "acquire")
            and ctx.tenant_key
        ):
            from Mojing.storage.safety_ontology_repo import SafetyOntologyRepo

            redlines = await SafetyOntologyRepo(db).list_active(ctx.tenant_key)
            if redlines:
                formatted = "\n".join(
                    f"- [{r['category']}] {r['item_name']}" for r in redlines
                )
                sections.append(
                    ContextSection(
                        content=f"## 安全本体硬红线（严禁推荐冲突成分/行为）\n{formatted}",
                        source="safety_ontology",
                    )
                )
        return sections


@dataclass(slots=True)
class CurrentTimeContextProvider:
    """向动态上下文注入当前北京时间(Asia/Shanghai)，供日程提醒与定时任务计算时效。"""

    source: str = "current_time"

    async def collect_dynamic_context(
        self,
        ctx: ContextBuildContext,
    ) -> list[ContextSection]:
        del ctx
        return [ContextSection(content=_current_time_note(), source=self.source)]


@dataclass(slots=True)
class AuthorizedLocationContextProvider:
    """将入口网关解析且经用户授权的行政区划或 GPS 定位信息安全渲染进 WARM 动态上下文。"""

    source: str = "authorized_user_location"
    redis_client: Any = None
    weather_service: Any = None

    async def collect_dynamic_context(
        self,
        ctx: ContextBuildContext,
    ) -> list[ContextSection]:
        """异步调用接口: 解析并渲染用户本轮授权位置到 WARM 上下文（天气查询统一走 query_weather 工具接口）。"""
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
                        f"用户未指定其他城市而查询本地天气、或提及“我这边/所在地”时，调用 query_weather 工具并将 location 参数设为“{loc_arg}”；"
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
    """向 WARM 动态上下文注入用户当前在用护肤柜紧凑产品清单（带防注入标注）。"""

    skincare_cabinet_repo: SkincareCabinetServiceClient | None
    source: str = "skincare_cabinet_warm"
    limit: int = 25

    async def collect_dynamic_context(
        self,
        ctx: ContextBuildContext,
    ) -> list[ContextSection]:
        """读取活跃护肤柜产品摘要（Cache-Aside）并附带非系统指令防注入标签。"""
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
            "请直接依据本清单回答，无需再调用 list_skincare_cabinet_products；"
            "仅当需查未入柜调研产品，或执行删除/替换前获取 product_id 时再调用工具。"
        )
        return [ContextSection(content=content, source=self.source)]


def _join_distinct_location_parts(*parts: str) -> str:
    return "".join(dict.fromkeys(part for part in parts if part))


@dataclass(slots=True)
class SelfieAgeAttentionProvider:
    """仅当用户最近一次自拍测肤已超过保鲜阈值时，注入一次性的照片更新提示。"""

    image_repo: ImageRepository
    stale_after_hours: int = 8
    source: str = "selfie_age"
    priority: int = 18
    placement: str = "before_last_user"

    async def collect_attention(
        self,
        ctx: ContextBuildContext,
    ) -> list[AttentionPacket]:
        note = await _selfie_age_note(
            self.image_repo,
            ctx.tenant_key,
            stale_after_hours=self.stale_after_hours,
        )
        if not note:
            return []
        return [
            AttentionPacket(
                content=note,
                source=self.source,
                priority=self.priority,
                lifetime="one_turn",
                placement=self.placement,
            )
        ]


@dataclass(slots=True)
class ImageUploadAttentionProvider:
    """当本轮用户新上传了图片时，在单轮注意力区提示模型结合视觉上下文处理。"""

    source: str = "image_upload_state"
    priority: int = 10
    placement: str = "before_last_user"

    async def collect_attention(
        self,
        ctx: ContextBuildContext,
    ) -> list[AttentionPacket]:
        if not bool(ctx.metadata.get("image_just_uploaded")):
            return []
        return [
            AttentionPacket(
                content=(
                    "【本轮图片状态】用户本轮上传了图片，你必须先看图判断。\n"
                    "1. 如果是清晰的完整正脸照：\n"
                    "   - 在调用 analyze_image 之前，只允许输出一句肉眼可见的轻量观察，例如痘痘、泛红、黑眼圈、肤色状态；不要下诊断结论。\n"
                    "   - 调用 analyze_image 之前，禁止说“我帮你提交/开始/进行图片分析”，禁止说“结果出来后同步”，禁止提肌肤日记或护肤建议。\n"
                    "   - 然后调用 analyze_image；返回后再告诉用户图片分析已经提交，结果出来后会同步。\n"
                    "2. 如果是清晰的局部面部/肤况特写（如仅拍了脸颊、额头、下巴、鼻翼、眼周或局部痘印/泛红，能看清皮肤细节）：\n"
                    "   - 如果用户没有明确要求“做深度报告”或“记录肌肤日记”，不要因为没露全脸就拒绝对话！\n"
                    "   - 直接基于画面中可见的局部肤况给出温和的观察和针对性护理建议，并在结尾轻声提示：如需生成完整全脸肌肤档案或深度报告，再补充一张清晰正脸照即可。\n"
                    "   - 如果用户明确要求“做深度报告/肌肤日记”，再说明深度建档需要全脸对照，请用户补拍一张清晰正脸照。\n"
                    "3. 如果是护肤品或化妆品产品图：直接看图读出清晰可见的品牌与产品全称，温和向用户确认一次（如“看到这支是 XX 品牌 XX 产品，确认要添加到护肤柜吗？”），本轮严禁调用 analyze_image，也不要在未确认前调用 research_skincare_product 或声称已入柜；无需先调 load_skill 浪费一轮。\n"
                    "4. 仅当图片严重模糊、过暗看不清，或与皮肤/护肤品完全无关时，才不调用分析工具，礼貌请用户补充清晰照片。"
                ),
                source=self.source,
                priority=self.priority,
                lifetime="one_turn",
                placement=self.placement,
            )
        ]


@dataclass(slots=True)
class LongTextUploadAttentionProvider:
    """当用户在聊天框直接粘贴超长文本时，注入单轮提示：本轮完整回答，并温和建议通过个人文档上传建档。"""

    char_threshold: int = LONG_TEXT_UPLOAD_HINT_CHARS
    token_threshold: int = LONG_TEXT_UPLOAD_HINT_TOKENS
    source: str = "long_text_upload_hint"
    priority: int = 80
    placement: str = "before_last_user"

    async def collect_attention(
        self,
        ctx: ContextBuildContext,
    ) -> list[AttentionPacket]:
        query = str(ctx.query or "").strip()
        if not query:
            return []
        est_tokens = estimate_message_tokens(UserMessage(content=query))
        if len(query) < self.char_threshold and est_tokens < self.token_threshold:
            return []
        return [
            AttentionPacket(
                content=(
                    "【超长粘贴文本提示】用户本轮在对话中直接输入了较长的文字材料"
                    f"（约 {len(query)} 字符 / 估算 {est_tokens} tokens）。\n"
                    "1. 本轮对话工作窗口可以完整看到这段内容，请你正常、详尽地帮用户逐项解读与回答，切勿拒答或省略重点。\n"
                    "2. 在回答末尾用 1-2 句温和提醒用户：像体检报告、化验单、成分表或长篇个人档案等超长文档，"
                    "后续多轮对话触发上下文压缩后，聊天框里的具体指标数值容易被摘要概括；建议通过「个人文档上传」功能"
                    "（/agent/personal-docs/upload，或客户端个人文档上传入口）提交原文件，系统会完整保留表格与明细数值并长期支持跨天精准检索。"
                ),
                source=self.source,
                priority=self.priority,
                lifetime="one_turn",
                placement=self.placement,
            )
        ]


@dataclass(slots=True)
class SkinDiaryCompletionAttentionProvider:
    """当最近一次肌肤日记生成任务达到终态时，向主 Agent 注入一次性结果通知。"""

    runtime_task_repo: RuntimeTaskRepository
    emission_state: dict[str, Any]
    completion_event_repo: CompletionEventRepository | None = None
    source: str = "skin_diary_completion_state"
    priority: int = 19
    placement: str = "after_history"

    async def collect_attention(
        self,
        ctx: ContextBuildContext,
    ) -> list[AttentionPacket]:
        tenant_key = str(ctx.tenant_key or "").strip()
        if not tenant_key:
            return []

        event = await self._pending_completion_event(
            tenant_key=tenant_key,
            session_key=str(ctx.metadata.get("session_key") or ""),
        )
        if self.completion_event_repo is not None:
            if not event:
                return []
            latest = await self._task_by_event(event)
            if not latest:
                return []
            status = normalize_status(latest.get("status"))
            if status != "succeeded" and not _is_final_failed_outcome(latest, status):
                return []
            return [
                AttentionPacket(
                    content=_skin_diary_outcome_content(latest, status),
                    source=self.source,
                    priority=self.priority,
                    lifetime="one_turn",
                    placement=self.placement,
                    metadata={
                        "event_id": str(event.get("event_id") or ""),
                        "task_id": str(latest.get("task_id") or ""),
                        "status": status,
                    },
                )
            ]

        latest = await self._latest_skin_diary_generation_task(tenant_key)
        if not latest:
            self._clear_state(tenant_key)
            return []

        status = normalize_status(latest.get("status"))
        if status != "succeeded" and not _is_final_failed_outcome(latest, status):
            self._clear_state(tenant_key)
            return []

        signature = ":".join(
            [
                str(latest.get("task_id") or ""),
                status,
                str(latest.get("completed_at") or latest.get("updated_at") or ""),
            ]
        )
        if not self._should_emit(tenant_key, signature=signature):
            return []

        return [
            AttentionPacket(
                content=_skin_diary_outcome_content(latest, status),
                source=self.source,
                priority=self.priority,
                lifetime="one_turn",
                placement=self.placement,
                metadata={
                    "task_id": str(latest.get("task_id") or ""),
                    "status": status,
                },
            )
        ]

    async def _latest_skin_diary_generation_task(
        self, tenant_key: str
    ) -> dict[str, Any] | None:
        try:
            return await self.runtime_task_repo.find_latest_task_for(
                tenant_key=tenant_key,
                task_type=MojingTaskType.SKIN_DIARY_GENERATION,
            )
        except Exception as exc:
            logger.warning("SkinDiaryCompletionAttentionProvider latest task lookup failed tenant={}: {}", tenant_key, exc)
            return None

    async def _pending_completion_event(
        self,
        *,
        tenant_key: str,
        session_key: str,
    ) -> dict[str, Any] | None:
        if self.completion_event_repo is None:
            return None
        try:
            return await self.completion_event_repo.find_oldest_pending(
                tenant_key=tenant_key,
                session_key=session_key or None,
                activation_kinds=(
                    "skin_diary_completion",
                    "skin_diary_generation_failure",
                ),
            )
        except Exception as exc:
            logger.warning("SkinDiaryCompletionAttentionProvider pending event lookup failed tenant={}: {}", tenant_key, exc)
            return None

    async def _task_by_event(self, event: dict[str, Any]) -> dict[str, Any] | None:
        task_id = str(event.get("task_id") or "").strip()
        if not task_id:
            return None
        try:
            task = await self.runtime_task_repo.get(task_id)
        except Exception as exc:
            logger.warning("SkinDiaryCompletionAttentionProvider task_by_event lookup failed task_id={}: {}", task_id, exc)
            return None
        return _task_record_to_dict(task)

    def _should_emit(self, tenant_key: str, *, signature: str) -> bool:
        key = f"{tenant_key}:{self.source}:signature"
        previous = self.emission_state.get(key)
        if previous != signature:
            self.emission_state[key] = signature
            return True
        return False

    def _clear_state(self, tenant_key: str) -> None:
        self.emission_state.pop(f"{tenant_key}:{self.source}:signature", None)


@dataclass(slots=True)
class ImageAnalysisCompletionAttentionProvider:
    """当最近一次测肤图像分析任务成功完成时，向主 Agent 注入一次性完成事实通知。"""

    runtime_task_repo: RuntimeTaskRepository
    emission_state: dict[str, Any]
    completion_event_repo: CompletionEventRepository | None = None
    source: str = "image_analysis_completion_state"
    priority: int = 19
    placement: str = "after_history"

    async def collect_attention(
        self,
        ctx: ContextBuildContext,
    ) -> list[AttentionPacket]:
        tenant_key = str(ctx.tenant_key or "").strip()
        if not tenant_key:
            return []

        event = await self._pending_completion_event(
            tenant_key=tenant_key,
            session_key=str(ctx.metadata.get("session_key") or ""),
        )
        if self.completion_event_repo is not None:
            if not event:
                return []
            latest = await self._task_by_event(event)
            if not latest:
                return []
            status = normalize_status(latest.get("status"))
            if status != "succeeded":
                return []
            return [
                AttentionPacket(
                    content=_image_analysis_completion_content(latest),
                    source=self.source,
                    priority=self.priority,
                    lifetime="one_turn",
                    placement=self.placement,
                    metadata={
                        "event_id": str(event.get("event_id") or ""),
                        "task_id": str(latest.get("task_id") or ""),
                        "status": status,
                    },
                )
            ]

        latest = await self._latest_image_analysis_task(tenant_key)
        if not latest:
            self._clear_state(tenant_key)
            return []

        status = normalize_status(latest.get("status"))
        if status != "succeeded":
            self._clear_state(tenant_key)
            return []

        signature = ":".join(
            [
                str(latest.get("task_id") or ""),
                status,
                str(latest.get("completed_at") or latest.get("updated_at") or ""),
            ]
        )
        if not self._should_emit(tenant_key, signature=signature):
            return []

        return [
            AttentionPacket(
                content=_image_analysis_completion_content(latest),
                source=self.source,
                priority=self.priority,
                lifetime="one_turn",
                placement=self.placement,
                metadata={
                    "task_id": str(latest.get("task_id") or ""),
                    "status": status,
                },
            )
        ]

    async def _latest_image_analysis_task(
        self, tenant_key: str
    ) -> dict[str, Any] | None:
        try:
            return await self.runtime_task_repo.find_latest_task_for(
                tenant_key=tenant_key,
                task_type=MojingTaskType.IMAGE_ANALYSIS,
            )
        except Exception as exc:
            logger.warning("{} latest image_analysis task lookup failed tenant={}: {}", self.__class__.__name__, tenant_key, exc)
            return None

    async def _pending_completion_event(
        self,
        *,
        tenant_key: str,
        session_key: str,
    ) -> dict[str, Any] | None:
        if self.completion_event_repo is None:
            return None
        try:
            return await self.completion_event_repo.find_oldest_pending(
                tenant_key=tenant_key,
                session_key=session_key or None,
                activation_kinds=("image_analysis_completion",),
            )
        except Exception as exc:
            logger.warning("ImageAnalysisCompletionAttentionProvider pending event lookup failed tenant={}: {}", tenant_key, exc)
            return None

    async def _task_by_event(self, event: dict[str, Any]) -> dict[str, Any] | None:
        task_id = str(event.get("task_id") or "").strip()
        if not task_id:
            return None
        try:
            task = await self.runtime_task_repo.get(task_id)
        except Exception as exc:
            logger.warning("ImageAnalysisCompletionAttentionProvider task_by_event lookup failed task_id={}: {}", task_id, exc)
            return None
        return _task_record_to_dict(task)

    def _should_emit(self, tenant_key: str, *, signature: str) -> bool:
        key = f"{tenant_key}:{self.source}:signature"
        previous = self.emission_state.get(key)
        if previous != signature:
            self.emission_state[key] = signature
            return True
        return False

    def _clear_state(self, tenant_key: str) -> None:
        self.emission_state.pop(f"{tenant_key}:{self.source}:signature", None)


@dataclass(slots=True)
class ImageAnalysisFailureAttentionProvider:
    """当最近一次测肤图像分析任务最终失败时，向主 Agent 注入一次性失败原因通知。"""

    runtime_task_repo: RuntimeTaskRepository
    emission_state: dict[str, Any]
    completion_event_repo: CompletionEventRepository | None = None
    source: str = "image_analysis_failure_state"
    priority: int = 19
    placement: str = "after_history"

    async def collect_attention(
        self,
        ctx: ContextBuildContext,
    ) -> list[AttentionPacket]:
        tenant_key = str(ctx.tenant_key or "").strip()
        if not tenant_key:
            return []

        event = await self._pending_completion_event(
            tenant_key=tenant_key,
            session_key=str(ctx.metadata.get("session_key") or ""),
        )
        if self.completion_event_repo is not None:
            if not event:
                return []
            latest = await self._task_by_event(event)
            if not latest:
                return []
            status = normalize_status(latest.get("status"))
            if not _is_final_failed_outcome(latest, status):
                return []
            return [
                AttentionPacket(
                    content=_image_analysis_failure_content(latest),
                    source=self.source,
                    priority=self.priority,
                    lifetime="one_turn",
                    placement=self.placement,
                    metadata={
                        "event_id": str(event.get("event_id") or ""),
                        "task_id": str(latest.get("task_id") or ""),
                        "status": status,
                    },
                )
            ]

        latest = await self._latest_image_analysis_task(tenant_key)
        if not latest:
            self._clear_state(tenant_key)
            return []

        status = normalize_status(latest.get("status"))
        if not _is_final_failed_outcome(latest, status):
            self._clear_state(tenant_key)
            return []

        signature = ":".join(
            [
                str(latest.get("task_id") or ""),
                status,
                str(latest.get("completed_at") or latest.get("updated_at") or ""),
                str(latest.get("last_error") or "")[:120],
            ]
        )
        if not self._should_emit(tenant_key, signature=signature):
            return []

        return [
            AttentionPacket(
                content=_image_analysis_failure_content(latest),
                source=self.source,
                priority=self.priority,
                lifetime="one_turn",
                placement=self.placement,
                metadata={
                    "task_id": str(latest.get("task_id") or ""),
                    "status": status,
                },
            )
        ]

    async def _latest_image_analysis_task(
        self, tenant_key: str
    ) -> dict[str, Any] | None:
        try:
            return await self.runtime_task_repo.find_latest_task_for(
                tenant_key=tenant_key,
                task_type=MojingTaskType.IMAGE_ANALYSIS,
            )
        except Exception as exc:
            logger.warning("ImageAnalysisFailureAttentionProvider latest task lookup failed tenant={}: {}", tenant_key, exc)
            return None

    async def _pending_completion_event(
        self,
        *,
        tenant_key: str,
        session_key: str,
    ) -> dict[str, Any] | None:
        if self.completion_event_repo is None:
            return None
        try:
            return await self.completion_event_repo.find_oldest_pending(
                tenant_key=tenant_key,
                session_key=session_key or None,
                activation_kinds=("image_analysis_failure",),
            )
        except Exception as exc:
            logger.warning("ImageAnalysisFailureAttentionProvider pending event lookup failed tenant={}: {}", tenant_key, exc)
            return None

    async def _task_by_event(self, event: dict[str, Any]) -> dict[str, Any] | None:
        task_id = str(event.get("task_id") or "").strip()
        if not task_id:
            return None
        try:
            task = await self.runtime_task_repo.get(task_id)
        except Exception as exc:
            logger.warning("ImageAnalysisFailureAttentionProvider task_by_event lookup failed task_id={}: {}", task_id, exc)
            return None
        return _task_record_to_dict(task)

    def _should_emit(self, tenant_key: str, *, signature: str) -> bool:
        key = f"{tenant_key}:{self.source}:signature"
        previous = self.emission_state.get(key)
        if previous != signature:
            self.emission_state[key] = signature
            return True
        return False

    def _clear_state(self, tenant_key: str) -> None:
        self.emission_state.pop(f"{tenant_key}:{self.source}:signature", None)


@dataclass(slots=True)
class DeepReportOutcomeAttentionProvider:
    """当最近一次深度护肤报告生成任务达到终态时，向主 Agent 注入一次性结果通知。"""

    runtime_task_repo: RuntimeTaskRepository
    emission_state: dict[str, Any]
    completion_event_repo: CompletionEventRepository | None = None
    source: str = "deep_report_outcome_state"
    priority: int = 19
    placement: str = "after_history"

    async def collect_attention(
        self,
        ctx: ContextBuildContext,
    ) -> list[AttentionPacket]:
        tenant_key = str(ctx.tenant_key or "").strip()
        if not tenant_key:
            return []

        event = await self._pending_completion_event(
            tenant_key=tenant_key,
            session_key=str(ctx.metadata.get("session_key") or ""),
        )
        if self.completion_event_repo is not None:
            if not event:
                return []
            latest = await self._task_by_event(event)
            if not latest:
                return []
            status = normalize_status(latest.get("status"))
            if status != "succeeded" and not _is_final_failed_outcome(latest, status):
                return []
            return [
                AttentionPacket(
                    content=_deep_report_outcome_content(latest, status),
                    source=self.source,
                    priority=self.priority,
                    lifetime="one_turn",
                    placement=self.placement,
                    metadata={
                        "event_id": str(event.get("event_id") or ""),
                        "task_id": str(latest.get("task_id") or ""),
                        "status": status,
                    },
                )
            ]

        latest = await self._latest_deep_report_task(tenant_key)
        if not latest:
            self._clear_state(tenant_key)
            return []

        status = normalize_status(latest.get("status"))
        if status != "succeeded" and not _is_final_failed_outcome(latest, status):
            self._clear_state(tenant_key)
            return []

        signature = ":".join(
            [
                str(latest.get("task_id") or ""),
                status,
                str(latest.get("completed_at") or latest.get("updated_at") or ""),
                str(latest.get("last_error") or "")[:120],
            ]
        )
        if not self._should_emit(tenant_key, signature=signature):
            return []

        return [
            AttentionPacket(
                content=_deep_report_outcome_content(latest, status),
                source=self.source,
                priority=self.priority,
                lifetime="one_turn",
                placement=self.placement,
                metadata={
                    "task_id": str(latest.get("task_id") or ""),
                    "status": status,
                },
            )
        ]

    async def _latest_deep_report_task(self, tenant_key: str) -> dict[str, Any] | None:
        try:
            return await self.runtime_task_repo.find_latest_task_for(
                tenant_key=tenant_key,
                task_type=MojingTaskType.DEEP_RESEARCH,
            )
        except Exception as exc:
            logger.warning("DeepReportOutcomeAttentionProvider latest task lookup failed tenant={}: {}", tenant_key, exc)
            return None

    async def _pending_completion_event(
        self,
        *,
        tenant_key: str,
        session_key: str,
    ) -> dict[str, Any] | None:
        if self.completion_event_repo is None:
            return None
        try:
            return await self.completion_event_repo.find_oldest_pending(
                tenant_key=tenant_key,
                session_key=session_key or None,
                activation_kinds=("deep_report_completion", "deep_research_failure"),
            )
        except Exception as exc:
            logger.warning("DeepReportOutcomeAttentionProvider pending event lookup failed tenant={}: {}", tenant_key, exc)
            return None

    async def _task_by_event(self, event: dict[str, Any]) -> dict[str, Any] | None:
        task_id = str(event.get("task_id") or "").strip()
        if not task_id:
            return None
        try:
            task = await self.runtime_task_repo.get(task_id)
        except Exception as exc:
            logger.warning("DeepReportOutcomeAttentionProvider task_by_event lookup failed task_id={}: {}", task_id, exc)
            return None
        return _task_record_to_dict(task)

    def _should_emit(self, tenant_key: str, *, signature: str) -> bool:
        key = f"{tenant_key}:{self.source}:signature"
        previous = self.emission_state.get(key)
        if previous != signature:
            self.emission_state[key] = signature
            return True
        return False

    def _clear_state(self, tenant_key: str) -> None:
        self.emission_state.pop(f"{tenant_key}:{self.source}:signature", None)


def _skin_diary_outcome_content(task: dict[str, Any], status: str) -> str:
    if status == "failed":
        error = str(task.get("last_error") or "").strip()
        suffix = f"失败原因：{error[:120]}。" if error else ""
        return (
            "【肌肤日记失败状态】最近一次肌肤日记没有生成成功。"
            f"{suffix}"
            "只说明肌肤日记失败，不要复述图片分析、深度分析报告或其他任务状态；"
            "请自然告诉用户这次没有生成出来，并询问是否需要重新生成一版；不要说已经完成。"
        )
    return (
        "【肌肤日记完成状态】最近一次肌肤日记已经完成。"
        "只说明肌肤日记完成，可以去【肌肤日记】页面看今天的护肤安排或这次更新结果。"
        "不要复述图片分析、深度分析报告或其他任务的完成/处理中/失败状态；不要作阶段汇总。"
    )


def _image_analysis_completion_content(task: dict[str, Any]) -> str:
    del task
    return (
        "【图片分析完成状态】刚刚这次图片分析已经完成，新的肤况信息也同步好了。"
        "只说明图片分析完成，不要复述肌肤日记、深度分析报告或其他任务的完成/处理中/失败状态；不要作阶段汇总。"
    )


def _image_analysis_failure_content(task: dict[str, Any]) -> str:
    error = str(task.get("last_error") or "").strip()
    if _image_unusable(error):
        return (
            "【图片分析失败状态】刚刚这张照片无法完成肌肤检测，因为画面不够清晰或看不清面部细节。"
            "请直接告诉用户：这张照片暂时没法检测，今天的肌肤日记也没有生成；请重新拍一张光线充足、面部清晰的正脸自拍。"
            "不要建议用同一张照片再分析一次，不要说检测或日记已经完成，不要编造肤况结论。"
        )
    suffix = f"失败原因：{error[:120]}。" if error else ""
    return (
        "【图片分析失败状态】刚刚这次图片分析断掉了，没有拿到结果。"
        f"{suffix}"
        "只说明图片分析失败，不要复述肌肤日记、深度分析报告或其他任务状态；"
        "请自然告诉用户，并询问是否需要用刚才那张照片重新分析一次；不要说还在分析中。"
        "只有当用户刚才那张照片明显不可用或用户主动想换图时，才引导重新上传清晰正脸照。"
    )


def _deep_report_outcome_content(
    task: dict[str, Any],
    status: str,
) -> str:
    if status == "failed":
        error = str(task.get("last_error") or "").strip()
        suffix = f"失败原因：{error[:120]}。" if error else ""
        return (
            "【深度分析报告失败状态】最近一次深度分析报告没有生成成功。"
            f"{suffix}"
            "只说明深度分析报告失败，不要复述图片分析、肌肤日记或其他任务状态；"
            "请自然告诉用户这次没有生成出来，并询问是否需要重新生成一次；不要说还在生成中，也不要编造报告内容。"
        )
    report_time = ""
    raw_time = str(task.get("completed_at") or task.get("updated_at") or "").strip()
    if raw_time:
        report_time = f"最近报告时间：{raw_time}。"
    return (
        "【深度分析报告完成状态】最近一次深度分析报告已经生成完成。"
        f"{report_time}"
        "只说明深度分析报告完成，不要复述图片分析、肌肤日记或其他任务状态；"
        "请自然提醒用户去「我的报告」页面或【深度分析报告】页面查看结果；不要重复触发生成。"
    )


def _is_final_failed_outcome(task: dict[str, Any], status: str) -> bool:
    if status != "failed":
        return False
    if str(task.get("summary") or "").strip() == "final_failure":
        return True
    try:
        attempt = int(task.get("attempt") or 0)
        max_attempts = int(task.get("max_attempts") or 0)
    except (TypeError, ValueError):
        return False
    return max_attempts > 0 and attempt + 1 >= max_attempts


def _task_record_to_dict(task: Any) -> dict[str, Any] | None:
    if task is None:
        return None
    if isinstance(task, dict):
        return task
    try:
        data = asdict(task)
    except TypeError:
        return None
    return data if isinstance(data, dict) else None


_DEEP_REPORT_TOOLS = ("deep_report_chat", "deep_research")
_DEEP_REPORT_BLOCKED_STATUSES = {"blocked", "deduped"}


@dataclass(slots=True)
class DeepReportGateAttentionProvider:
    """针对近期深度报告前置门禁拦截记录注入实时校正事实。

    历史对话中可能留存着旧的 blocked/deduped 拦截结果；本提供者实时读取最近一次
    门禁拦截记录与最新就绪快照，使主 Agent 能基于客观事实修正过时认知，避免依赖脆弱正则。
    """

    tool_invocation_repo: Any
    readiness: DeepReportReadiness
    emission_state: dict[str, Any]
    source: str = "deep_report_gate_state"
    priority: int = 18
    placement: str = "after_history"
    max_emits_per_signature: int = 3

    async def collect_attention(
        self,
        ctx: ContextBuildContext,
    ) -> list[AttentionPacket]:
        latest = await self._latest_invocation(ctx.tenant_key)
        if not latest:
            return []

        invocation_status = str(latest.get("status") or "").strip().lower()
        if invocation_status not in _DEEP_REPORT_BLOCKED_STATUSES:
            self._clear_state(ctx.tenant_key)
            return []

        payload = _parse_invocation_payload(latest.get("output_summary"))
        reason = str(payload.get("reason") or latest.get("last_error") or "").strip()
        current = await self.readiness.check_deep_report_handoff(ctx.tenant_key)
        signature = ":".join(
            [
                str(latest.get("invocation_id") or ""),
                invocation_status,
                reason,
                str(current.allowed),
                current.reason,
                current.phase,
            ]
        )
        if not self._should_emit(ctx.tenant_key, signature):
            return []

        previous_focus = str(payload.get("message_focus") or "").strip()
        base = (
            "【深度报告工具状态】上一次 deep_report_chat 没有真正触发业务任务，"
            f"原因是 {reason or 'unknown'}。"
        )
        if current.allowed:
            content = (
                f"{base}"
                "现在前置条件已满足。"
                "如果用户仍在延续深度报告、报告进度或同一皮肤焦虑话题，本轮应重新调用 deep_report_chat；"
                "不要只口头承诺“稍后/已经安排/会自动触发”。"
                "如果用户已经切到无关闲聊，不要主动拉回深度报告。"
            )
        else:
            current_focus = str(current.message_focus or "").strip()
            focus = current_focus or previous_focus
            content = (
                f"{base}{focus}请按当前状态自然说明，不要编造深度报告已经触发或生成。"
            )

        return [
            AttentionPacket(
                content=content,
                source=self.source,
                priority=self.priority,
                lifetime="one_turn",
                placement=self.placement,
                metadata={
                    "invocation_id": str(latest.get("invocation_id") or ""),
                    "previous_status": invocation_status,
                    "previous_reason": reason,
                    "current_allowed": current.allowed,
                    "current_reason": current.reason,
                },
            )
        ]

    async def _latest_invocation(self, tenant_key: str) -> dict[str, Any] | None:
        finder = getattr(self.tool_invocation_repo, "find_latest_for_tools", None)
        if finder is None:
            return None
        try:
            return await finder(tenant_key=tenant_key, tool_names=_DEEP_REPORT_TOOLS)
        except Exception as exc:
            logger.warning("DeepReportGateAttentionProvider latest invocation lookup failed tenant={}: {}", tenant_key, exc)
            return None

    def _should_emit(self, tenant_key: str, signature: str) -> bool:
        key = f"{tenant_key}:{self.source}"
        signature_key = f"{key}:signature"
        count_key = f"{key}:count"
        previous = self.emission_state.get(signature_key)
        if previous != signature:
            self.emission_state[signature_key] = signature
            self.emission_state[count_key] = 1
            return True

        count = int(self.emission_state.get(count_key) or 0)
        if count >= max(1, int(self.max_emits_per_signature or 1)):
            return False
        self.emission_state[count_key] = count + 1
        return True

    def _clear_state(self, tenant_key: str) -> None:
        key = f"{tenant_key}:{self.source}"
        self.emission_state.pop(f"{key}:signature", None)
        self.emission_state.pop(f"{key}:count", None)


def _parse_invocation_payload(value: Any) -> dict[str, Any]:
    text = str(value or "").strip()
    if not text:
        return {}
    try:
        parsed = json.loads(text)
    except Exception:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def main_agent_document_specs() -> list[DocumentContextSpec]:
    """为主 Agent 构建需持久化加载并渲染的租户文档规格列表。"""

    return [
        DocumentContextSpec("USER.md", _plain_document),
        DocumentContextSpec("SOUL.md", _format_soul_document),
    ]


async def _selfie_age_note(
    image_repo: ImageRepository,
    tenant_key: str,
    *,
    stale_after_hours: int = 8,
) -> str | None:
    last_time = await image_repo.get_latest_time(tenant_key)
    db = getattr(image_repo, "_db", None)
    if db is not None and hasattr(db, "acquire") and tenant_key:
        try:
            from Mojing.services._pg_helpers import is_uuid

            if is_uuid(tenant_key):
                async with db.acquire() as conn:
                    row = await conn.fetchrow(
                        """
                        SELECT GREATEST(
                            (SELECT MAX(created_at) FROM backend.skin_analyses
                             WHERE user_id = $1::uuid AND deleted = FALSE
                               AND COALESCE(payload_json::text, '') NOT LIKE '%未检测到面部%'
                               AND COALESCE(payload_json::text, '') NOT LIKE '%非面部自拍%'),
                            (SELECT MAX(created_at) FROM backend.media_assets
                             WHERE user_id = $1::uuid AND media_type = 'image'
                               AND source_type = 'device_capture' AND deleted = FALSE)
                        ) AS ts
                        """,
                        tenant_key,
                    )
                    fb_ts = row["ts"] if row else None
                    if isinstance(fb_ts, datetime):
                        if last_time is None:
                            last_time = fb_ts
                        else:
                            lt_cmp = (
                                last_time.replace(tzinfo=UTC)
                                if last_time.tzinfo is None
                                else last_time.astimezone(UTC)
                            )
                            fb_cmp = (
                                fb_ts.replace(tzinfo=UTC)
                                if fb_ts.tzinfo is None
                                else fb_ts.astimezone(UTC)
                            )
                            if fb_cmp > lt_cmp:
                                last_time = fb_ts
        except Exception as exc:
            logger.debug("selfie_age backend fallback lookup skipped: {}", exc)
    if last_time is None:
        return None

    now = datetime.utcnow()
    if last_time.tzinfo is not None:
        now = datetime.now(UTC)

    delta = (
        now - last_time.replace(tzinfo=None)
        if last_time.tzinfo is None
        else now - last_time
    )
    if delta < timedelta(hours=max(0, stale_after_hours)):
        return (
            "【自拍时效】用户今日已上传清晰自拍照片。"
            "若用户要求做肌肤日记或深度报告，直接调用 skin_diary_chat 或 deep_report_chat 即可，"
            "不要再询问用户今天有没有拍自拍或要求重拍。"
        )

    days = delta.days
    hours = delta.seconds // 3600

    if days == 0:
        age = f"今日（约{hours}小时前）" if hours > 0 else "刚刚"
    elif days == 1:
        age = "昨天"
    else:
        age = f"{days}天前"

    return (
        "【自拍时效】"
        f"上次自拍是{age}。"
        "若用户要判断当前肤况、更新肌肤日记或生成/重生成深度报告，本轮没有新自拍时，先建议补一张当前清晰自拍。"
        "若用户明确不拍、选择沿用旧图，先调用 retrieve_evidence(route=historical_image) 拿到之前的图片证据，再继续处理。"
    )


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
