"""Mojing business providers for SimpleClaw context and attention.

SimpleClaw owns the provider protocols and rendering rules. This module owns
Mojing-specific database reads and wording.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any, Callable

from simpleclaw.context.providers import (
    AttentionPacket,
    ContextBuildContext,
    ContextSection,
)

if TYPE_CHECKING:
    from Mojing.storage.document_repo import DocumentRepository
    from Mojing.storage.image_repo import ImageRepository
    from Mojing.storage.tenant_state_repo import TenantStateRepository
    from Mojing.storage.topic_repo import TopicRepository


DocumentFormatter = Callable[[str], str]
SessionKeyFactory = Callable[[str], str]


@dataclass(frozen=True, slots=True)
class DocumentContextSpec:
    """How to render one tenant document into dynamic context."""

    doc_name: str
    formatter: DocumentFormatter


@dataclass(slots=True)
class DocumentContextProvider:
    """Reads tenant documents and renders them as dynamic background context."""

    document_repo: "DocumentRepository"
    specs: list[DocumentContextSpec]
    source: str = "document_context"

    async def collect_dynamic_context(
        self,
        ctx: ContextBuildContext,
    ) -> list[ContextSection]:
        sections: list[ContextSection] = []
        for spec in self.specs:
            content = await self.document_repo.get(ctx.tenant_key, spec.doc_name)
            if not content or not content.strip():
                continue
            rendered = spec.formatter(content.strip())
            if rendered and rendered.strip():
                sections.append(ContextSection(content=rendered, source=self.source))
        return sections


@dataclass(slots=True)
class CurrentTimeContextProvider:
    """Injects current Beijing time for reminders and scheduled tasks."""

    source: str = "current_time"

    async def collect_dynamic_context(
        self,
        ctx: ContextBuildContext,
    ) -> list[ContextSection]:
        del ctx
        return [ContextSection(content=_current_time_note(), source=self.source)]


@dataclass(slots=True)
class SelfieAgeContextProvider:
    """Injects the age of the latest user selfie as background context."""

    image_repo: "ImageRepository"
    source: str = "selfie_age"

    async def collect_dynamic_context(
        self,
        ctx: ContextBuildContext,
    ) -> list[ContextSection]:
        note = await _selfie_age_note(self.image_repo, ctx.tenant_key)
        if not note:
            return []
        return [ContextSection(content=note, source=self.source)]


@dataclass(slots=True)
class ImageUploadAttentionProvider:
    """Current-turn reminder for newly uploaded images."""

    source: str = "image_upload_state"
    priority: int = 10
    placement: str = "after_history"

    async def collect_attention(
        self,
        ctx: ContextBuildContext,
    ) -> list[AttentionPacket]:
        if not bool(ctx.metadata.get("image_just_uploaded")):
            return []
        return [AttentionPacket(
            content=(
                "【本轮图片状态】用户本轮上传了图片；后端不会自动分析，必须由你先看图判断。"
                "如果图片清晰、像用户本人/正脸自拍、且和皮肤状态相关，并且用户当前意图是在看肤况/分析皮肤/确认痘痘泛红等问题，"
                "请先自然接住，然后同一轮调用 analyze_image 触发后台基础图片分析。"
                "如果图片模糊、光线太差、不是用户本人、不是皮肤相关，或当前对话不需要分析，不要调用 analyze_image；"
                "请温柔说明需要清晰正脸照，或直接围绕用户当前意图自然回应。"
                "analyze_image 只表示开始后台基础分析，不代表分析已经完成；不要在本轮派发子 Agent，不要调用 deep_report_chat。"
            ),
            source=self.source,
            priority=self.priority,
            lifetime="one_turn",
            placement=self.placement,
        )]


@dataclass(slots=True)
class TopicAttentionProvider:
    """Renders cold-path topic state as a current attention reminder."""

    topic_repo: "TopicRepository"
    source: str = "topic_reminder"
    priority: int = 20
    placement: str = "before_last_user"
    tenant_state_repo: "TenantStateRepository | None" = None
    session_key_for: SessionKeyFactory | None = None
    seed_initial_from_stage: bool = False

    async def collect_attention(
        self,
        ctx: ContextBuildContext,
    ) -> list[AttentionPacket]:
        topic_key = self.session_key_for(ctx.tenant_key) if self.session_key_for else ctx.tenant_key
        state = await self.topic_repo.get(topic_key)
        if not state and self.seed_initial_from_stage and self.tenant_state_repo is not None:
            try:
                stage = await self.tenant_state_repo.get_stage(ctx.tenant_key)
                from Mojing.agent.cold_path import _initial_topic_state
                state = _initial_topic_state(stage)
            except Exception:
                state = None
        if not state:
            return []

        from Mojing.agent.cold_path import build_reminder
        content = build_reminder(state)
        if not content:
            return []
        return [AttentionPacket(
            content=content,
            source=self.source,
            priority=self.priority,
            lifetime="until_changed",
            placement=self.placement,
        )]


@dataclass(slots=True)
class EvidenceAttentionProvider:
    """Hints the model to use the unified evidence retrieval entry point."""

    source: str = "evidence_retrieval_hint"
    priority: int = 12
    placement: str = "before_last_user"

    async def collect_attention(
        self,
        ctx: ContextBuildContext,
    ) -> list[AttentionPacket]:
        from Mojing.evidence import route_evidence_query

        route = route_evidence_query(
            ctx.query,
            has_current_media=bool(ctx.metadata.get("image_just_uploaded")),
        )
        if route.kind == "none":
            return []

        if route.kind == "historical_image":
            focus = (
                "用户的问题需要查看历史图片证据后再回答。"
                "请先用一句温暖简短的话告知用户稍等，然后调用 retrieve_evidence。"
                "不要先调用文字记忆；工具返回历史图片后，再基于图片回答。"
            )
        else:
            focus = (
                "用户的问题需要查看历史文字记忆后再回答。"
                "请先用一句温暖简短的话告知用户稍等，然后调用 retrieve_evidence。"
                "工具返回后，结合召回内容回答；不要编造记忆。"
            )

        return [AttentionPacket(
            content=f"【需要补充证据】{focus}",
            source=self.source,
            priority=self.priority,
            lifetime="one_turn",
            placement=self.placement,
            metadata={"route": route.kind, "reason": route.reason},
        )]


def main_agent_document_specs() -> list[DocumentContextSpec]:
    """Document specs for the main Mojing agent."""

    return [
        DocumentContextSpec("USER.md", _plain_document),
        DocumentContextSpec("SOUL.md", _format_soul_document),
        DocumentContextSpec("BOUNDARIES.md", _format_boundaries_document),
    ]


async def _selfie_age_note(image_repo: "ImageRepository", tenant_key: str) -> str | None:
    last_time = await image_repo.get_latest_time(tenant_key)
    if last_time is None:
        return None

    now = datetime.utcnow()
    if last_time.tzinfo is not None:
        now = datetime.now(timezone.utc)

    delta = now - last_time.replace(tzinfo=None) if last_time.tzinfo is None else now - last_time
    days = delta.days
    hours = delta.seconds // 3600

    if days == 0:
        age = f"今日（约{hours}小时前）" if hours > 0 else "刚刚"
    elif days == 1:
        age = "昨天"
    else:
        age = f"{days}天前"

    return f"用户上次发送自拍：{age}"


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
        "【用户沟通偏好 · SOUL.md】\n"
        "以下是该用户明确表达过的长期沟通偏好，本轮回复要遵守：\n\n"
        + content.strip()
    )


def _format_boundaries_document(content: str) -> str:
    return (
        "【用户红线 · 不要触碰】\n"
        "以下话题用户已明确拒绝，本轮不要主动提起：\n\n"
        + content.strip()
        + "\n\n如果她**自己**重新起头其中某条，可以接；不要绕回劝说。"
    )
