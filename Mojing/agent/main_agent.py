"""MainAgent — 主 Agent 的装配层。

对称于 SubagentBase + SkinDiarySubagent：把主 Agent 的"稳定前缀 / 工具 /
动态段落 / reminder"装配职责从 SessionStore、config、server 三处收拢到这里。

SessionStore 冷启动时调用：
  - make_context_builder(tenant_key, stage) → ContextBuilder
  - make_tool_registry(tenant_key, stage)   → ToolRegistry

_run_main_turn 每轮调用：
  - fetch_dynamic_sections(tenant_key) → list[str]（USER.md + 自拍时距）
  - fetch_reminder(tenant_key)         → str | None（话题追踪）
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Callable

from simpleclaw.context.builder import ContextBuilder
from simpleclaw.tools.base import Tool
from simpleclaw.tools.registry import ToolRegistry

from Mojing.config import load_stable_sections
from Mojing.storage.memory_repo import MySQLMemory

if TYPE_CHECKING:
    from Mojing.storage.database import Database
    from Mojing.storage.document_repo import DocumentRepository
    from Mojing.storage.deep_report_repo import DeepReportRepository
    from Mojing.storage.image_repo import ImageRepository
    from Mojing.storage.runtime_task_repo import RuntimeTaskRepository
    from Mojing.storage.tenant_state_repo import TenantStateRepository
    from Mojing.storage.topic_repo import TopicRepository


async def _selfie_age_note(image_repo: "ImageRepository", tenant_key: str) -> str | None:
    """返回用户距上次发送自拍的时距文本，供 Agent 判断是否引导发送新照片。"""
    last_time = await image_repo.get_latest_time(tenant_key)
    if last_time is None:
        return None

    now = datetime.utcnow()
    if last_time.tzinfo is not None:
        now = datetime.now(timezone.utc)

    delta = now - last_time.replace(tzinfo=None) if last_time.tzinfo is None else now - last_time
    days  = delta.days
    hours = delta.seconds // 3600

    if days == 0:
        age = f"今日（约{hours}小时前）" if hours > 0 else "刚刚"
    elif days == 1:
        age = "昨天"
    else:
        age = f"{days}天前"

    return f"用户上次发送自拍：{age}"


def _current_time_note() -> str:
    """返回当前时间提示，供 Agent 计算未来提醒时间。"""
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


class MainAgent:
    """主 Agent 的装配层。

    持有所有装配所需的依赖；SessionStore / _run_main_turn 只调它的方法，
    不需要知道 USER.md / 自拍时距 / 话题 reminder / stable_sections 的具体来源。
    """

    _VALID_STAGES: tuple[str, ...] = ("novice", "explore", "mature")

    def __init__(
        self,
        *,
        db: "Database",
        document_repo: "DocumentRepository",
        image_repo: "ImageRepository",
        topic_repo: "TopicRepository",
        base_registry: ToolRegistry,
        tool_factories: list[Callable[[str], Tool]] | None = None,
        staged_tool_factories: list[tuple[frozenset[str], Callable[[str], Tool]]] | None = None,
        runtime_task_repo: "RuntimeTaskRepository | None" = None,
        deep_report_repo: "DeepReportRepository | None" = None,
        tenant_state_repo: "TenantStateRepository | None" = None,
    ) -> None:
        self._db = db
        self._document_repo = document_repo
        self._image_repo = image_repo
        self._topic_repo = topic_repo
        self._base_registry = base_registry
        self._tool_factories = tool_factories or []
        self._staged_tool_factories = staged_tool_factories or []
        self._runtime_task_repo = runtime_task_repo
        self._deep_report_repo = deep_report_repo
        self._tenant_state_repo = tenant_state_repo

        # 启动时预热所有合法阶段的 stable_sections（文件 I/O 只发生一次）
        self._stable_cache: dict[str, list[str]] = {
            s: load_stable_sections(stage=s) for s in self._VALID_STAGES
        }

    # ------------------------------------------------------------------
    # 冷启动装配（SessionStore.get_or_create 调用）
    # ------------------------------------------------------------------

    async def make_context_builder(self, tenant_key: str, stage: str = "novice") -> ContextBuilder:
        """为指定租户 + 阶段创建 ContextBuilder。

        stable_sections 从启动时预热的缓存取；记忆走 MySQLMemory（source=main）。
        """
        stable = self._stable_cache.get(stage) or self._stable_cache["novice"]
        memory = MySQLMemory(db=self._db, tenant_key=tenant_key, source="main")
        return ContextBuilder(
            stable_sections=stable,
            memory=memory,
            tenant_key=tenant_key,
            cache_lane="main_agent",
        )

    def make_tool_registry(self, tenant_key: str, stage: str = "novice") -> ToolRegistry:
        """为指定租户 + 阶段组装 ToolRegistry。

        base_registry 的工具原样复制；tool_factories 按 tenant_key 实例化；
        staged_tool_factories 只在当前 stage 命中时实例化。
        """
        reg = ToolRegistry(
            runtime_services=self._base_registry.runtime_services,
            tool_lifecycle=self._make_tool_lifecycle(),
        )
        for tool in self._base_registry.tools:
            if hasattr(tool, "set_context"):
                raise ValueError(
                    f"Contextual base tool '{tool.name}' must be registered via tool_factories"
                )
            reg.register(tool)
        for factory in self._tool_factories:
            reg.register(factory(tenant_key))
        for allowed_stages, factory in self._staged_tool_factories:
            if stage in allowed_stages:
                reg.register(factory(tenant_key))
        return reg

    def _make_tool_lifecycle(self):
        from simpleclaw.harness.lifecycle import ToolLifecycle
        from Mojing.harness.readiness import DeepReportReadiness, HistoricalImageReadiness, ImageAnalysisReadiness
        from Mojing.harness.tool_gates import DeepReportGate, HistoricalImageGate

        image_analysis_readiness = ImageAnalysisReadiness(
            image_repo=self._image_repo,
            document_repo=self._document_repo,
        )
        deep_report_readiness = DeepReportReadiness(
            document_repo=self._document_repo,
            image_repo=self._image_repo,
            image_analysis_readiness=image_analysis_readiness,
            runtime_task_repo=self._runtime_task_repo,
            deep_report_repo=self._deep_report_repo,
        )
        historical_image_readiness = HistoricalImageReadiness(image_repo=self._image_repo)
        return ToolLifecycle(before_tool_hooks=[
            HistoricalImageGate(historical_image_readiness),
            DeepReportGate(deep_report_readiness),
        ])

    # ------------------------------------------------------------------
    # 每轮动态段落（_run_main_turn 调用）
    # ------------------------------------------------------------------

    async def fetch_dynamic_sections(
        self,
        tenant_key: str,
        *,
        image_just_uploaded: bool = False,
    ) -> list[str]:
        """获取本轮对话注入系统提示的动态段落。

        顺序：
          1. USER.md（用户稳定画像）
          2. SOUL.md（用户沟通偏好）
          3. BOUNDARIES.md（用户红线）
          4. 当前时间提示（计算提醒 / cron 的未来时间）
          5. 自拍时距提示（引导 Agent 适时请求新照片）
          6. 运行状态摘要（本轮上传 / 图片分析 / 深度报告）

        话题追踪 reminder 不在此处——通过 fetch_reminder() 单独返回，
        由 ReactLoop.run(reminder=...) 冒泡到最后一条用户消息前。
        """
        sections: list[str] = []

        content = await self._document_repo.get(tenant_key, "USER.md")
        if content and content.strip():
            sections.append(content.strip())

        soul = await self._document_repo.get(tenant_key, "SOUL.md")
        if soul and soul.strip():
            sections.append(
                "【用户沟通偏好 · SOUL.md】\n"
                "以下是该用户明确表达过的长期沟通偏好，本轮回复要遵守：\n\n"
                + soul.strip()
            )

        boundaries = await self._document_repo.get(tenant_key, "BOUNDARIES.md")
        if boundaries and boundaries.strip():
            sections.append(
                "【用户红线 · 不要触碰】\n"
                "以下话题用户已明确拒绝，本轮不要主动提起：\n\n"
                + boundaries.strip()
                + "\n\n如果她**自己**重新起头其中某条，可以接；不要绕回劝说。"
            )

        sections.append(_current_time_note())

        selfie_note = await _selfie_age_note(self._image_repo, tenant_key)
        if selfie_note:
            sections.append(selfie_note)

        if image_just_uploaded:
            sections.append(
                "【本轮状态】用户本轮上传了图片；后端会自动处理图片分析。"
                "不要调用 analyze_image，不要提及后台处理状态，不要在本轮派发子 Agent；"
                "请直接基于可见图片自然回应。"
            )

        image_analysis_status = await self._image_analysis_status_note(tenant_key)
        if image_analysis_status:
            sections.append(image_analysis_status)

        deep_report_status = await self._deep_report_status_note(tenant_key)
        if deep_report_status:
            sections.append(deep_report_status)

        return sections

    async def _image_analysis_status_note(self, tenant_key: str) -> str | None:
        """给主 Agent 注入最近一次图片分析的短状态摘要。"""
        from Mojing.harness.readiness import ImageAnalysisReadiness

        image_status = await ImageAnalysisReadiness(
            image_repo=getattr(self, "_image_repo", None),
            document_repo=getattr(self, "_document_repo", None),
        ).get_latest_status(tenant_key)
        if image_status.latest_job is not None:
            status = image_status.phase
            facts = image_status.facts
            updated = facts.get("latest_image_updated_at") or facts.get("latest_image_at") or ""

            prefix = f"【图片分析状态】最近一次图片分析：{status or 'unknown'}"
            if updated:
                prefix += f"（更新时间：{updated}）"
            prefix += "。"
            if status in {"stored", "queued", "running", "triggered"}:
                return prefix + "结构化画像尚未完成；不要编造分析结果。"
            if status == "profile_available":
                return prefix + "画像已生成，可能仍在同步 USER.md；若 USER.md 没有 Learned Skin Profile，不要编造。"
            if status == "user_md_synced":
                return prefix + "已同步进 USER.md；优先基于 USER.md 的 Learned Skin Profile 回答。"
            elif status == "failed":
                last_error = str(facts.get("latest_image_last_error") or "").strip()
                detail = f"内部失败原因：{last_error[:160]}。" if last_error else ""
                return prefix + detail + "用户询问分析结果时，说明暂时没有成功并引导重新上传清晰照片。"
            return prefix

        if self._runtime_task_repo is None:
            return None

        latest_task = await self._runtime_task_repo.find_latest_task_for(
            tenant_key=tenant_key,
            task_type="image_analysis",
        )
        if not latest_task:
            return None

        status = str(latest_task.get("status") or "").strip()
        updated = latest_task.get("updated_at") or latest_task.get("created_at") or ""
        last_error = str(latest_task.get("last_error") or "").strip()

        prefix = f"【图片分析状态】最近一次图片分析任务：{status or 'unknown'}"
        if updated:
            prefix += f"（更新时间：{updated}）"
        prefix += "。"
        if status in {"queued", "running", "triggered"}:
            return prefix + "结构化画像尚未完成；不要编造分析结果。"
        if status == "failed":
            detail = f"内部失败原因：{last_error[:160]}。" if last_error else ""
            return prefix + detail + "用户询问分析结果时，说明暂时没有成功并引导重新上传清晰照片。"
        if status == "succeeded":
            return prefix + "若 USER.md 有 Learned Skin Profile，优先基于它回答；否则不要编造结构化分析结果。"
        return prefix

    async def _deep_report_status_note(self, tenant_key: str) -> str | None:
        """给主 Agent 注入深度报告可用性/生成进度的短状态摘要。"""
        latest_report = None
        if self._deep_report_repo is not None:
            latest_report = await self._deep_report_repo.find_latest(tenant_key)

        latest_task = None
        if self._runtime_task_repo is not None:
            latest_task = await self._runtime_task_repo.find_latest_task_for(
                tenant_key=tenant_key,
                task_type="deep_research",
            )

        if not latest_report and not latest_task:
            return None

        parts: list[str] = []
        if latest_report:
            created = latest_report.get("create_time") or "未知时间"
            parts.append(f"最新报告已完成，生成时间：{created}；详细解读优先引导到【深度分析报告】会话框。")
        if latest_task:
            status = latest_task.get("status") or ""
            updated = latest_task.get("updated_at") or latest_task.get("created_at") or ""
            if status:
                suffix = f"（更新时间：{updated}）" if updated else ""
                parts.append(f"最近一次报告生成任务：{status}{suffix}。")
        if not parts:
            return None
        return "【深度分析报告状态】" + " ".join(parts)

    async def fetch_reminder(self, tenant_key: str) -> str | None:
        """返回话题追踪 reminder 文本，供 ReactLoop.run(reminder=...) 冒泡注入。

        reminder 插入到最后一条用户消息前（历史下方），紧贴生成点。

        新用户首次进来 topic_repo 是空的——根据 journey stage seed 一份初始
        pending（如新手期的"引导念咒语 / 引导上传自拍"），让 LLM 第一轮就有
        引导抓手。seed 状态不持久化（cold_path 会在本轮结束后落库）。
        """
        state = await self._topic_repo.get(tenant_key)
        if not state and self._tenant_state_repo is not None:
            try:
                stage = await self._tenant_state_repo.get_stage(tenant_key)
                from Mojing.agent.cold_path import _initial_topic_state
                state = _initial_topic_state(stage)
            except Exception:
                state = None
        if not state:
            return None
        from Mojing.agent.cold_path import build_reminder
        return build_reminder(state) or None
