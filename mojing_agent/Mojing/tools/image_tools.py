from __future__ import annotations

import hashlib
import json
import uuid
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from loguru import logger
from pydantic import BaseModel, Field

from Mojing.runtime.streams import MojingTaskStream
from Mojing.runtime.task_protocol import TaskEnvelope, make_trace_id
from Mojing.runtime.task_types import MojingTaskType
from Mojing.runtime.tool_runtime.results import tool_deduped, tool_submitted
from Mojing.storage.image_repo import ImageRepository, normalize_image_ref
from Mojing.tools.base import InjectedToolArg, Tool, ToolResult


def build_image_analysis_envelope(
    *,
    tenant_key: str,
    session_key: str,
    origin_session_key: str | None = None,
    image_ref: str,
    job_id: str | None = None,
    image_id: str | None = None,
    message_id: str | None = None,
    trace_id: str | None = None,
    query: str = "",
    source: str = "current_turn",
    after_complete: str = "none",
) -> TaskEnvelope:
    image_ref = normalize_image_ref(image_ref)
    from Mojing.infra.uuid_utils import new_uuid7_hex

    job_id = str(job_id or new_uuid7_hex())
    msg_id = message_id or job_id
    task_trace_id = str(trace_id or "").strip() or make_trace_id()
    image_id = str(image_id or hashlib.sha256(image_ref.encode()).hexdigest())
    payload_session_id = str(origin_session_key or "").strip() or session_key
    clean_after = str(after_complete or "none").strip().lower()
    if clean_after not in {"none", "skin_diary", "deep_report"}:
        clean_after = "none"

    payload = {
        "job_id": job_id,
        "tenant_key": tenant_key,
        "session_key": session_key,
        "origin_session_key": payload_session_id,
        "session_id": payload_session_id,
        "message_id": msg_id,
        "trace_id": task_trace_id,
        "image_id": image_id,
        "user_id": tenant_key,
        "query": query,
        "image": image_ref,
        "agent_state": "image_full",
        "source": source,
        "after_complete": clean_after,
    }

    return TaskEnvelope(
        task_type=MojingTaskType.IMAGE_ANALYSIS,
        payload=payload,
        stream=MojingTaskStream.IMAGE_ANALYSIS,
        tenant_key=tenant_key,
        session_key=session_key,
        trace_id=task_trace_id,
        scope_key=f"image_analysis:{tenant_key}:{image_id}",
        service_role="mojing:image-analysis",
    )


class AnalyzeImageArgs(BaseModel):
    after_complete: Literal["none", "skin_diary", "deep_report"] = Field(
        default="none",
        description=(
            "Optional deterministic continuation after skin image analysis succeeds. "
            "MUST stay 'none' unless the user EXPLICITLY asked in the current turn to generate "
            "today's skin diary ('skin_diary') or a deep skin report ('deep_report') right after photo analysis. "
            "When the user only uploads a photo or asks to check skin status, MUST be 'none'."
        ),
    )
    tenant_key: Annotated[str, InjectedToolArg] = Field(default="")
    session_key: Annotated[str, InjectedToolArg] = Field(default="")
    origin_session_key: Annotated[str, InjectedToolArg] = Field(default="")
    query: Annotated[str, InjectedToolArg] = Field(default="")
    media: Annotated[list[str], InjectedToolArg] = Field(default_factory=list)
    message_id: Annotated[str | None, InjectedToolArg] = Field(default=None)
    trace_id: Annotated[str | None, InjectedToolArg] = Field(default=None)
    owner_user_id: Annotated[str | None, InjectedToolArg] = Field(default=None)
    binding_id: Annotated[str | None, InjectedToolArg] = Field(default=None)


class AnalyzeImageTool(Tool):

    name = "analyze_image"
    description = (
        "Trigger image analysis after you judge the user's uploaded photo is clear, "
        "likely a face/selfie, and relevant to skin analysis."
    )
    args_schema = AnalyzeImageArgs

    needs_followup = True
    should_defer = True
    execution_mode = "durable"
    durable_action = "submitted"
    tool_category = "async_task"
    business_ref_type = "image_analysis_job"
    business_ref_id_field = "job_id"

    def __init__(
        self,
        *,
        image_repo: ImageRepository,
        runtime_task_repo=None,
        obligation_repo: Any | None = None,
        dedupe_window_s: int = 180,
    ) -> None:
        self._image_repo = image_repo
        self._runtime_task_repo = runtime_task_repo
        self._obligation_repo = obligation_repo
        self._dedupe_window_s = max(0, dedupe_window_s)

    async def prepare_task(
        self,
        *,
        after_complete: str = "none",
        tenant_key: str = "",
        session_key: str = "",
        origin_session_key: str = "",
        query: str = "",
        media: list[str] | None = None,
        message_id: str | None = None,
        trace_id: str | None = None,
        owner_user_id: str | None = None,
        binding_id: str | None = None,
        **_: Any,
    ) -> TaskEnvelope | ToolResult:
        eff_tenant = str(tenant_key or "").strip()
        eff_session = str(session_key or "").strip()
        eff_origin_session = str(origin_session_key or "").strip()
        eff_media = [
            normalize_image_ref(ref)
            for ref in list(media or [])
            if normalize_image_ref(ref)
        ]
        eff_owner = str(owner_user_id or "").strip() or None
        eff_binding = str(binding_id or "").strip() or None

        image_ref = ""
        source = "explicit"
        if eff_media:
            image_ref = normalize_image_ref(eff_media[-1])
            source = "current_turn"
        if (
            not image_ref
            and message_id
            and hasattr(self._image_repo, "get_latest_for_message")
        ):
            image_ref = normalize_image_ref(
                await self._image_repo.get_latest_for_message(
                    eff_tenant,
                    message_id,
                )
                or ""
            )
            if image_ref:
                source = "current_turn_capture"
        if not image_ref:
            image_ref = await self._image_repo.get_latest(eff_tenant) or ""
            source = "latest_known"
        if not image_ref:
            logger.warning(
                "analyze_image: no image available for tenant={}", eff_tenant
            )
            return ToolResult(
                content=json.dumps({"ok": False, "error": "no image available"}),
                ok=False,
            )

        deduped = await self._dedupe_existing_analysis(image_ref, tenant_key=eff_tenant)
        if deduped is not None:
            return deduped

        job = await self._find_reusable_uploaded_job(image_ref, tenant_key=eff_tenant)
        if job is None:
            try:
                job = await self._image_repo.create_job(
                    tenant_key=eff_tenant,
                    session_key=eff_session,
                    image_ref=image_ref,
                    message_id=message_id,
                    status="uploaded",
                    owner_user_id=eff_owner,
                    binding_id=eff_binding,
                )
            except TypeError:
                try:
                    job = await self._image_repo.create_job(
                        tenant_key=eff_tenant,
                        session_key=eff_session,
                        image_ref=image_ref,
                        message_id=message_id,
                        status="uploaded",
                    )
                except Exception as exc:
                    logger.warning(
                        "analyze_image create_job failed: tenant={} err={}",
                        eff_tenant,
                        exc,
                    )
                    return ToolResult(
                        content=json.dumps(
                            {
                                "ok": False,
                                "error": "failed to create image analysis job",
                            }
                        ),
                        ok=False,
                    )
            except Exception as exc:
                logger.warning(
                    "analyze_image create_job failed: tenant={} err={}", eff_tenant, exc
                )
                return ToolResult(
                    content=json.dumps(
                        {"ok": False, "error": "failed to create image analysis job"}
                    ),
                    ok=False,
                )

        return build_image_analysis_envelope(
            tenant_key=eff_tenant,
            session_key=eff_session,
            origin_session_key=eff_origin_session,
            image_ref=image_ref,
            job_id=str(job["job_id"]),
            image_id=str(job["image_id"]),
            message_id=message_id,
            trace_id=trace_id,
            query=query,
            source=source,
            after_complete=after_complete,
        )

    async def on_task_submitted(self, task: TaskEnvelope, queue_id: str) -> None:
        try:
            await self._image_repo.mark_queued(
                str(task.payload.get("job_id") or ""),
                task_id=task.task_id,
                queue_id=queue_id,
                payload=task.payload,
            )
        except Exception as exc:
            logger.warning(
                "analyze_image mark_queued failed: tenant={} job_id={} err={}",
                task.tenant_key,
                task.payload.get("job_id"),
                exc,
            )
        after_complete = str((task.payload or {}).get("after_complete") or "none").strip().lower()
        if after_complete in {"skin_diary", "deep_report"} and self._obligation_repo is not None:
            action_type = (
                "generate_skin_diary"
                if after_complete == "skin_diary"
                else "generate_deep_report"
            )
            origin_session = str(
                (task.payload or {}).get("origin_session_key") or task.session_key or ""
            ).strip()
            user_query = str((task.payload or {}).get("query") or "").strip()
            job_id = str((task.payload or {}).get("job_id") or "").strip()
            obl_payload: dict[str, Any] = {
                "source": "tool_explicit",
                "origin_session_key": origin_session,
                "dependency_ref_type": "runtime_task",
                "dependency_ref_id": task.task_id,
                "dependency_business_ref_type": "image_analysis_job",
                "dependency_business_ref_id": job_id,
            }
            if after_complete == "skin_diary":
                obl_payload["generation_input"] = {
                    "source": "mixed",
                    "evidence": user_query or "用户明确要求测肤完成后生成今日肌肤日记",
                    "regeneration_reason": "user_requested_after_image_analysis",
                }
            else:
                obl_payload["user_query"] = (
                    user_query or "用户明确要求测肤完成后生成深度分析报告"
                )
            try:
                await self._obligation_repo.create_pending(
                    tenant_key=task.tenant_key,
                    session_key=origin_session or task.session_key,
                    action_type=action_type,
                    dependency_type="image_analysis_succeeded",
                    payload=obl_payload,
                    evidence={
                        "user_message": user_query,
                        "dependency_ref_id": task.task_id,
                        "dependency_ref_type": "runtime_task",
                    },
                    dedupe_key=f"explicit:{task.tenant_key}:{task.task_id}:{action_type}",
                )
            except Exception as exc:
                logger.warning(
                    "analyze_image obligation create_pending failed: tenant={} task_id={} err={}",
                    task.tenant_key,
                    task.task_id,
                    exc,
                )
        logger.info(
            "analyze_image queued: tenant={} session_key={} message_id={} job_id={} queue_id={} image={}",
            task.tenant_key,
            task.session_key,
            task.payload.get("message_id") or "",
            task.payload.get("job_id"),
            queue_id,
            task.payload.get("image"),
        )

    async def _dedupe_existing_analysis(
        self, image_ref: str, *, tenant_key: str
    ) -> ToolResult | None:
        if self._dedupe_window_s <= 0:
            return None
        image_job_result, allow_runtime_fallback = await self._dedupe_by_image_job(
            image_ref, tenant_key=tenant_key
        )
        if image_job_result is not None:
            return image_job_result
        if not allow_runtime_fallback:
            return None
        return await self._dedupe_by_runtime_task(tenant_key=tenant_key)

    async def _dedupe_by_image_job(
        self, image_ref: str, *, tenant_key: str
    ) -> tuple[ToolResult | None, bool]:
        if not hasattr(self._image_repo, "find_latest_job"):
            return None, True
        try:
            latest = await self._image_repo.find_latest_job(tenant_key)
        except Exception as exc:
            logger.warning("analyze_image image job dedupe lookup failed: {}", exc)
            return None, True
        if not latest:
            return None, True
        latest_ref = str(latest.get("image_ref") or "").strip()
        if latest_ref != str(image_ref or "").strip():
            return None, False
        status = str(latest.get("status") or "").strip().lower()
        if status in {"uploaded", "stored", "failed"}:
            return None, False
        age_s = _age_seconds(latest.get("created_at") or latest.get("updated_at"))
        if age_s is None or age_s >= self._dedupe_window_s:
            return None, False
        return (
            _deduped_result(
                source="image_job",
                status=status or "unknown",
                job_id=str(latest.get("job_id") or ""),
                age_s=age_s,
            ),
            False,
        )

    async def _find_reusable_uploaded_job(
        self, image_ref: str, *, tenant_key: str
    ) -> dict[str, Any] | None:
        if not hasattr(self._image_repo, "find_latest_job"):
            return None
        try:
            latest = await self._image_repo.find_latest_job(tenant_key)
        except Exception as exc:
            logger.warning("analyze_image uploaded job lookup failed: {}", exc)
            return None
        if not latest:
            return None
        if str(latest.get("image_ref") or "").strip() != str(image_ref or "").strip():
            return None
        status = str(latest.get("status") or "").strip().lower()
        if status not in {"uploaded", "stored"}:
            return None
        return latest

    async def _dedupe_by_runtime_task(self, *, tenant_key: str) -> ToolResult | None:
        if self._runtime_task_repo is None or not hasattr(
            self._runtime_task_repo, "find_latest_task_for"
        ):
            return None
        try:
            latest = await self._runtime_task_repo.find_latest_task_for(
                tenant_key=tenant_key,
                task_type=MojingTaskType.IMAGE_ANALYSIS,
            )
        except Exception as exc:
            logger.warning("analyze_image runtime dedupe lookup failed: {}", exc)
            return None
        if not latest:
            return None
        status = str(latest.get("status") or "").strip().lower()
        if status == "failed":
            return None
        age_s = _age_seconds(latest.get("created_at") or latest.get("updated_at"))
        if age_s is None or age_s >= self._dedupe_window_s:
            return None
        return _deduped_result(
            source="runtime_task",
            status=status or "unknown",
            task_id=str(latest.get("task_id") or ""),
            age_s=age_s,
        )

    def durable_result(self, task: TaskEnvelope, queue_id: str) -> ToolResult:
        after_complete = str((task.payload or {}).get("after_complete") or "none").strip().lower()
        return tool_submitted(
            tool=self.name,
            task_id=task.task_id,
            queue_id=queue_id,
            job_id=task.payload.get("job_id"),
            after_complete=after_complete,
            business_ref_type=self.business_ref_type,
            business_ref_id=task.payload.get("job_id"),
            message_focus=self._submitted_message_focus(after_complete),
            model_guidance=(
                "图片检测任务已提交后台队列，尚未完成。请如实告知检测已开始处理；"
                "仅当 after_complete 不为 none 时才可说明后续会自动生成对应产物，"
                "本轮严禁再调用 check_runtime_status、deep_research 或 generate_skin_diary。"
            ),
        )

    def _submitted_message_focus(self, after_complete: str = "none") -> str:
        if after_complete == "skin_diary":
            return "已提交这张照片的肤况检测任务，检测完成后会自动为你生成今日肌肤日记。"
        if after_complete == "deep_report":
            return "已提交这张照片的肤况检测任务，检测完成后会自动为你生成深度分析报告。"
        return "已提交这张照片的肤况检测任务，检测结果出来后会同步给你。"


def _age_seconds(value: Any) -> float | None:
    dt = _coerce_datetime(value)
    if dt is None:
        return None
    now = (
        datetime.now(dt.tzinfo)
        if dt.tzinfo is not None
        else datetime.now(UTC).replace(tzinfo=None)
    )
    return max(0.0, (now - dt).total_seconds())


def _coerce_datetime(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value
    text = str(value or "").strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None


def _deduped_result(
    *,
    source: str,
    status: str,
    age_s: float,
    job_id: str = "",
    task_id: str = "",
) -> ToolResult:
    extra: dict[str, Any] = {
        "business_status": status,
        "age_seconds": int(age_s),
    }
    if job_id:
        extra["job_id"] = job_id
        extra["business_ref_type"] = "image_analysis_job"
        extra["business_ref_id"] = job_id
    if task_id:
        extra["task_id"] = task_id
    return tool_deduped(
        reason="recent_image_analysis_exists",
        phase="in_progress",
        source=source,
        runtime_task_status=status if source == "runtime_task" else None,
        message_focus=(
            "这张图片最近已经提交过基础图片分析，不要重复触发 analyze_image。"
            "如果用户追问专业分析结果，先正常聊天或说明基础分析仍在处理中。"
        ),
        **extra,
    )
