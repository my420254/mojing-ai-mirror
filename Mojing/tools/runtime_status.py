"""Runtime status query tool for Mojing async business tasks."""

from __future__ import annotations

import json
from datetime import datetime
from typing import TYPE_CHECKING, Any

from simpleclaw.tools.base import Tool, ToolResult
from Mojing.harness.readiness.base import ACTIVE_STATUSES, normalize_status, stringify_time
from Mojing.harness.readiness.image_analysis import (
    ImageAnalysisReadiness,
    normalize_image_analysis_phase,
)
from Mojing.runtime.task_types import MojingTaskType

if TYPE_CHECKING:
    from Mojing.storage.deep_report_repo import DeepReportRepository
    from Mojing.storage.document_repo import DocumentRepository
    from Mojing.storage.image_repo import ImageRepository
    from Mojing.storage.runtime_task_repo import RuntimeTaskRepository
    from Mojing.storage.skin_diary_result_repo import SkinDiaryResultRepository
    from Mojing.storage.skin_profile_repo import SkinProfileRepository


class CheckRuntimeStatusTool(Tool):
    """Read recent async task progress for the current user."""

    name = "check_runtime_status"
    description = "查询当前用户最近异步任务的进度或结果状态。这是只读工具，不会触发新任务。"
    parameters = {"type": "object", "properties": {}, "required": ["target"]}

    execution_mode = "inline"
    needs_followup = True
    tool_category = "sync_read"

    def __init__(
        self,
        *,
        runtime_task_repo: "RuntimeTaskRepository | None",
        image_repo: "ImageRepository | None" = None,
        document_repo: "DocumentRepository | None" = None,
        deep_report_repo: "DeepReportRepository | None" = None,
        skin_diary_result_repo: "SkinDiaryResultRepository | None" = None,
        skin_profile_repo: "SkinProfileRepository | None" = None,
        include_skin_diary: bool = True,
    ) -> None:
        self._runtime_task_repo = runtime_task_repo
        self._image_repo = image_repo
        self._document_repo = document_repo
        self._deep_report_repo = deep_report_repo
        self._skin_diary_result_repo = skin_diary_result_repo
        self._skin_profile_repo = skin_profile_repo
        self._tenant_key = "__default__"
        self._session_key = ""
        self._targets = _runtime_status_targets(include_skin_diary=include_skin_diary)
        self._allowed_targets = set(self._targets)
        self.description = _runtime_status_description(include_skin_diary=include_skin_diary)
        self.parameters = _runtime_status_parameters(self._targets)

    def set_context(self, *, tenant_key: str = "", session_key: str = "", **_: Any) -> None:
        if tenant_key:
            self._tenant_key = tenant_key
        if session_key:
            self._session_key = session_key

    def validate_params(self, params: dict[str, Any]) -> list[str]:
        target = str(params.get("target") or "").strip()
        if target not in self._allowed_targets:
            return [f"target must be one of {'/'.join(self._targets)}"]
        return []

    async def execute(self, target: str = "all_recent") -> ToolResult:
        tenant_key = str(self._tenant_key or "").strip()
        target = str(target or "all_recent").strip()
        if target not in self._allowed_targets:
            return _json_result({
                "ok": False,
                "target": target,
                "status": "unsupported_target",
                "user_visible_summary": "我现在还不能查询这个状态。",
                "model_guidance": "按当前阶段可见能力回答，不要编造任务结果。",
            }, ok=False)
        if not tenant_key or tenant_key == "__default__":
            return _json_result({
                "ok": False,
                "target": target,
                "status": "missing_context",
                "user_visible_summary": "我现在没法定位到你的任务状态。",
                "model_guidance": "请简短说明暂时查不到状态，不要编造任务结果。",
            }, ok=False)

        if target == "image_analysis":
            payload = await self._image_analysis_status(tenant_key)
        elif target == "deep_report":
            payload = await self._deep_report_status(tenant_key)
        elif target == "skin_diary":
            payload = await self._skin_diary_status(tenant_key)
        else:
            payload = await self._all_recent_status(tenant_key)
        return _json_result(payload)

    async def _image_analysis_status(self, tenant_key: str) -> dict[str, Any]:
        readiness = await ImageAnalysisReadiness(
            image_repo=self._image_repo,
            document_repo=self._document_repo,
            skin_profile_repo=self._skin_profile_repo,
        ).get_latest_status(tenant_key)
        latest_task = await self._latest_task(tenant_key, MojingTaskType.IMAGE_ANALYSIS)
        latest_profile = None
        if self._skin_profile_repo is not None:
            latest_profile = await self._skin_profile_repo.get_latest(tenant_key)

        task_status = _status_of(latest_task)
        phase = readiness.phase
        status = task_status if task_status in ACTIVE_STATUSES else phase
        if task_status == "failed" or phase == "failed":
            status = "failed"
        elif phase == "ready":
            status = "succeeded"

        payload = {
            "ok": True,
            "target": "image_analysis",
            "status": status or "unknown",
            "phase": phase,
            **_image_consistency(task_status=task_status, phase=phase),
            "latest_task": _task_view(latest_task),
            "latest_image_job": _image_job_view(readiness.latest_job, phase=phase),
            "latest_profile": _profile_view(latest_profile),
        }
        payload.update(_image_guidance(status=status, phase=phase))
        return payload

    async def _deep_report_status(self, tenant_key: str) -> dict[str, Any]:
        latest_task = await self._latest_task(tenant_key, MojingTaskType.DEEP_RESEARCH)
        task_status = _status_of(latest_task)
        image_readiness = await ImageAnalysisReadiness(
            image_repo=self._image_repo,
            document_repo=self._document_repo,
            skin_profile_repo=self._skin_profile_repo,
        ).get_latest_status(tenant_key)
        image_phase = image_readiness.phase
        latest_report = None
        if self._deep_report_repo is not None:
            latest_report = await self._deep_report_repo.find_latest(tenant_key)
            report_user_id = _payload_user_id(latest_task)
            if latest_report is None and report_user_id and report_user_id != tenant_key:
                latest_report = await self._deep_report_repo.find_latest(report_user_id)

        current_report_done = await self._deep_report_current_task_done(
            latest_task=latest_task,
            tenant_key=tenant_key,
        )
        if task_status in ACTIVE_STATUSES:
            status = task_status
        elif task_status == "failed":
            status = "failed"
        elif task_status == "succeeded":
            status = "succeeded" if current_report_done else "result_missing"
        elif latest_task is not None:
            status = task_status or "unknown"
        elif latest_report is not None:
            status = "historical_available"
        else:
            status = "not_started"

        payload = {
            "ok": True,
            "target": "deep_report",
            "status": status,
            **_result_consistency(
                task_status=task_status,
                has_result=current_report_done,
                result_name="report",
            ),
            "latest_task": _task_view(latest_task),
            "latest_report": _report_view(latest_report),
            "prerequisite": _deep_report_prerequisite_view(image_readiness),
        }
        payload.update(_deep_report_guidance(status, image_phase=image_phase))
        return payload

    async def _deep_report_current_task_done(
        self,
        *,
        latest_task: dict[str, Any] | None,
        tenant_key: str,
    ) -> bool:
        if latest_task is None or self._deep_report_repo is None:
            return False
        if _status_of(latest_task) != "succeeded":
            return False
        if not hasattr(self._deep_report_repo, "has_done_since"):
            return False

        payload = latest_task.get("payload") if isinstance(latest_task.get("payload"), dict) else {}
        report_user_id = str(payload.get("user_id") or tenant_key or "").strip()
        created_at = latest_task.get("created_at") or ""
        if not report_user_id or not created_at:
            return False
        trace_id = str(payload.get("trace_id") or latest_task.get("trace_id") or "").strip() or None
        report_id = str(payload.get("report_id") or "").strip() or None
        return bool(await self._deep_report_repo.has_done_since(
            tenant_key=report_user_id,
            since=created_at,
            trace_id=trace_id,
            report_id=report_id,
        ))

    async def _skin_diary_status(self, tenant_key: str) -> dict[str, Any]:
        latest_task = await self._latest_task(tenant_key, MojingTaskType.SKIN_DIARY_GENERATION)
        task_status = _status_of(latest_task)
        latest_result = None
        if self._skin_diary_result_repo is not None:
            latest_result = await self._skin_diary_result_repo.get_latest(tenant_key)

        current_result = await self._skin_diary_current_task_result(
            latest_task=latest_task,
            tenant_key=tenant_key,
        )
        result_for_view = current_result or latest_result
        if task_status in ACTIVE_STATUSES:
            status = task_status
        elif task_status == "failed":
            status = "failed"
        elif task_status == "succeeded":
            status = "succeeded" if current_result is not None else "result_missing"
        elif latest_task is not None:
            status = task_status or "unknown"
        elif latest_result is not None:
            status = "historical_available"
        else:
            status = "not_started"

        payload = {
            "ok": True,
            "target": "skin_diary",
            "status": status,
            **_result_consistency(
                task_status=task_status,
                has_result=current_result is not None,
                result_name="skin_diary_result",
            ),
            "latest_task": _task_view(latest_task),
            "latest_result": _skin_diary_view(result_for_view),
        }
        payload.update(_skin_diary_guidance(status))
        return payload

    async def _skin_diary_current_task_result(
        self,
        *,
        latest_task: dict[str, Any] | None,
        tenant_key: str,
    ) -> dict[str, Any] | None:
        if latest_task is None or self._skin_diary_result_repo is None:
            return None
        if _status_of(latest_task) != "succeeded":
            return None
        if not hasattr(self._skin_diary_result_repo, "get_latest_updated_since"):
            return None

        payload = latest_task.get("payload") if isinstance(latest_task.get("payload"), dict) else {}
        result_tenant_key = str(payload.get("tenant_key") or tenant_key or "").strip()
        created_at = latest_task.get("created_at") or ""
        if not result_tenant_key or not created_at:
            return None
        return await self._skin_diary_result_repo.get_latest_updated_since(
            result_tenant_key,
            created_at,
        )

    async def _all_recent_status(self, tenant_key: str) -> dict[str, Any]:
        tasks = []
        if self._runtime_task_repo is not None:
            tasks = await self._runtime_task_repo.list_recent(tenant_key=tenant_key, limit=8)
        business_tasks = [_runtime_business_task_view(task) for task in tasks if _is_business_task(task)]
        business_tasks = [task for task in business_tasks if task]
        focus_task = business_tasks[0] if business_tasks else None
        return {
            "ok": True,
            "target": "all_recent",
            "status": "available" if business_tasks else "empty",
            "focus_task": focus_task,
            "recent_tasks": business_tasks[:3],
            "user_visible_summary": _all_recent_user_summary(focus_task),
            "model_guidance": (
                "优先根据 focus_task 回答用户当前追问的那一个任务；如果 focus_task 为空，就说明暂时没有查到相关后台任务。不要暴露内部 task_id、时间戳或无关内部任务。"
                if business_tasks else
                "告诉用户暂时没有查到正在处理或刚完成的任务，不要编造结果。"
            ),
        }

    async def _latest_task(self, tenant_key: str, task_type: str) -> dict[str, Any] | None:
        if self._runtime_task_repo is None:
            return None
        return await self._runtime_task_repo.find_latest_task_for(
            tenant_key=tenant_key,
            task_type=str(task_type),
        )


def _runtime_status_targets(*, include_skin_diary: bool) -> list[str]:
    targets = ["image_analysis", "deep_report"]
    if include_skin_diary:
        targets.append("skin_diary")
    targets.append("all_recent")
    return targets


def _runtime_status_description(*, include_skin_diary: bool) -> str:
    subjects = "图片分析、深度报告"
    if include_skin_diary:
        subjects += "、肌肤日记"
    return (
        "查询当前用户最近异步任务的进度或结果状态。"
        f"当用户询问{subjects}是否完成/失败/还要多久/在哪里看时使用。"
        "这是只读工具，不会触发新任务。"
    )


def _runtime_status_parameters(targets: list[str]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {
            "target": {
                "type": "string",
                "enum": list(targets),
                "description": "要查询的异步任务类型。",
            }
        },
        "required": ["target"],
    }


def _json_result(payload: dict[str, Any], *, ok: bool = True) -> ToolResult:
    return ToolResult(content=json.dumps(payload, ensure_ascii=False, default=str), ok=ok)


def _status_of(task: dict[str, Any] | None) -> str:
    return normalize_status((task or {}).get("status"))


def _payload_user_id(task: dict[str, Any] | None) -> str:
    payload = (task or {}).get("payload")
    if not isinstance(payload, dict):
        return ""
    return str(payload.get("user_id") or "").strip()


def _task_view(task: dict[str, Any] | None) -> dict[str, Any] | None:
    if not task:
        return None
    return {
        "task_type": task.get("task_type"),
        "status": task.get("status"),
        "created_at": _fmt(task.get("created_at")),
        "updated_at": _fmt(task.get("updated_at")),
        "completed_at": _fmt(task.get("completed_at")),
        "last_error": task.get("last_error"),
    }


def _is_business_task(task: dict[str, Any] | None) -> bool:
    if not task:
        return False
    task_type = str(task.get("task_type") or "").strip()
    return task_type not in {"postprocess", "structured_memory", "memory_extract"}


def _runtime_business_task_view(task: dict[str, Any] | None) -> dict[str, Any] | None:
    if not task:
        return None
    return {
        "task_type": task.get("task_type"),
        "status": task.get("status"),
        "last_error": task.get("last_error"),
    }


def _all_recent_user_summary(focus_task: dict[str, Any] | None) -> str:
    if not focus_task:
        return "我这边暂时没查到最近的后台任务。"
    task_type = str(focus_task.get("task_type") or "").strip()
    status = normalize_status(focus_task.get("status"))
    if task_type == MojingTaskType.CABINET_PRODUCT_RESEARCH:
        if status in ACTIVE_STATUSES:
            return "产品资料调研还在处理中。"
        if status == "failed":
            return "最近一次产品资料调研失败了。"
        if status == "succeeded":
            return "产品资料调研已经完成。"
    if task_type == MojingTaskType.IMAGE_ANALYSIS:
        if status in ACTIVE_STATUSES:
            return "图片分析还在处理中。"
        if status == "failed":
            return "最近一次图片分析失败了。"
        if status == "succeeded":
            return "图片分析已经完成。"
    if task_type == MojingTaskType.DEEP_RESEARCH:
        if status in ACTIVE_STATUSES:
            return "深度报告还在生成中。"
        if status == "failed":
            return "最近一次深度报告生成失败了。"
        if status == "succeeded":
            return "深度报告已经生成。"
    if task_type == MojingTaskType.SKIN_DIARY_GENERATION:
        if status in ACTIVE_STATUSES:
            return "肌肤日记还在生成中。"
        if status == "failed":
            return "最近一次肌肤日记生成失败了。"
        if status == "succeeded":
            return "肌肤日记已经生成。"
    return "我查到了最近任务。"


def _image_job_view(job: dict[str, Any] | None, *, phase: str = "") -> dict[str, Any] | None:
    if not job:
        return None
    raw_status = str(job.get("status") or "").strip()
    return {
        "job_id": job.get("job_id"),
        "business_phase": phase or normalize_image_analysis_phase(raw_status),
        "status_raw": raw_status,
        "created_at": _fmt(job.get("created_at")),
        "updated_at": _fmt(job.get("updated_at")),
        "last_error": job.get("last_error"),
    }


def _profile_view(profile: dict[str, Any] | None) -> dict[str, Any] | None:
    if not profile:
        return None
    return {
        "profile_id": profile.get("profile_id"),
        "sync_status": profile.get("sync_status"),
        "created_at": _fmt(profile.get("created_at")),
        "updated_at": _fmt(profile.get("updated_at")),
    }


def _report_view(report: dict[str, Any] | None) -> dict[str, Any] | None:
    if not report:
        return None
    raw_status = str(report.get("status") or "").strip()
    return {
        "report_id": report.get("report_id"),
        "business_phase": _report_business_phase(raw_status),
        "status_raw": raw_status,
        "create_time": _fmt(report.get("create_time")),
        "update_time": _fmt(report.get("update_time")),
        "summary": report.get("summary"),
    }


def _deep_report_prerequisite_view(readiness: Any) -> dict[str, Any]:
    latest_job = getattr(readiness, "latest_job", None)
    return {
        "image_analysis_phase": getattr(readiness, "phase", "") or "",
        "latest_image_job": _image_job_view(latest_job, phase=getattr(readiness, "phase", "") or ""),
        "has_fresh_image_today": bool(getattr(readiness, "has_fresh_image_today", False)),
        "has_learned_skin_profile": bool(getattr(readiness, "has_learned_skin_profile", False)),
    }


def _skin_diary_view(result: dict[str, Any] | None) -> dict[str, Any] | None:
    if not result:
        return None
    raw_state = str(result.get("state") or "").strip()
    return {
        "diary_state": raw_state,
        "state_raw": raw_state,
        "summary": result.get("summary"),
        "diary_date": result.get("diary_date"),
        "diary_slot": result.get("diary_slot"),
        "create_time": result.get("create_time"),
        "update_time": result.get("update_time"),
        "analyzed_at": result.get("analyzed_at"),
    }


def _report_business_phase(status: Any) -> str:
    raw = str(status or "").strip().lower()
    if raw == "done":
        return "available"
    if raw in {"error", "failed"}:
        return "failed"
    return raw or "unknown"


def _image_consistency(*, task_status: str, phase: str) -> dict[str, str]:
    business_done = phase in {"profile_sync_pending", "profile_sync_failed", "ready"}
    business_active = phase in ACTIVE_STATUSES
    if business_done and task_status in ACTIVE_STATUSES:
        return {
            "consistency": "stale_runtime",
            "consistency_note": "图片业务结果已可用，但 runtime task 仍显示进行中；以业务结果为准。",
        }
    if business_done and task_status == "failed":
        return {
            "consistency": "runtime_failed_after_business_done",
            "consistency_note": "图片业务结果已可用，但 runtime task 标记失败；以业务结果为准，并保留排障信号。",
        }
    if business_active and task_status == "succeeded":
        return {
            "consistency": "stale_business",
            "consistency_note": "runtime task 已完成，但图片业务阶段仍未完成；回答时不要编造画像结果。",
        }
    return {"consistency": "ok", "consistency_note": ""}


def _result_consistency(*, task_status: str, has_result: bool, result_name: str) -> dict[str, str]:
    if has_result and task_status in ACTIVE_STATUSES:
        return {
            "consistency": "stale_runtime",
            "consistency_note": f"{result_name} 已落库，但 runtime task 仍显示进行中；以业务结果为准。",
        }
    if has_result and task_status == "failed":
        return {
            "consistency": "runtime_failed_after_business_done",
            "consistency_note": f"{result_name} 已落库，但 runtime task 标记失败；以业务结果为准，并保留排障信号。",
        }
    if not has_result and task_status == "succeeded":
        return {
            "consistency": "stale_business",
            "consistency_note": f"runtime task 已完成，但还没有查到 {result_name}；不要编造业务结果。",
        }
    return {"consistency": "ok", "consistency_note": ""}


def _image_guidance(*, status: str, phase: str) -> dict[str, str]:
    if status in ACTIVE_STATUSES or phase == "asset_available":
        return {
            "user_visible_summary": "图片分析还没有完成。",
            "model_guidance": "不要编造图片分析结果；可以告诉用户还在处理中，或引导她稍后再问。",
        }
    if phase == "profile_sync_pending":
        return {
            "user_visible_summary": "基础图片分析已经出结果，画像还在同步到用户档案。",
            "model_guidance": "可以说明基础分析已有结果但档案同步未完成；不要说深度报告前置条件已经全部完成。",
        }
    if phase == "profile_sync_failed":
        return {
            "user_visible_summary": "基础图片分析已经出结果，但画像同步到用户档案失败了。",
            "model_guidance": "不要说深度报告前置条件已经完成；请提示稍后重试，必要时重新上传清晰正脸照。",
        }
    if status == "failed":
        return {
            "user_visible_summary": "最近一次图片分析没有成功。",
            "model_guidance": "说明这次分析没成功，并引导用户重新上传一张清晰正脸照。",
        }
    if status == "succeeded":
        return {
            "user_visible_summary": "图片分析已经完成。",
            "model_guidance": "若 USER.md 有 Learned Skin Profile，基于它回答；不要编造未落库字段。",
        }
    if phase == "no_photo":
        return {
            "user_visible_summary": "还没有可查询的图片分析任务。",
            "model_guidance": "如果用户需要看肤况，请温柔引导上传清晰正脸照。",
        }
    return {
        "user_visible_summary": "图片分析状态已查询。",
        "model_guidance": "根据 status/phase 简短回答，不要暴露内部字段。",
    }


def _deep_report_guidance(status: str, *, image_phase: str = "") -> dict[str, str]:
    if status in ACTIVE_STATUSES:
        return {
            "user_visible_summary": "深度报告还在生成中。",
            "model_guidance": "告诉用户报告还在生成，不要重复触发，也不要编造报告内容；深度报告通常需要一段时间。",
        }
    if status == "failed":
        return {
            "user_visible_summary": "最近一次深度报告生成失败。",
            "model_guidance": "说明暂时没成功，可引导稍后重试或去深度报告会话继续处理。",
        }
    if status == "succeeded":
        return {
            "user_visible_summary": "深度报告已经生成。",
            "model_guidance": "引导用户去深度分析报告会话或报告页查看；只复述已知报告内容。",
        }
    if status == "historical_available":
        return {
            "user_visible_summary": "当前没有查到正在生成或刚完成的新深度报告，但有历史深度报告可查看。",
            "model_guidance": "不要说本次报告已经好了；说明当前没有新报告任务，如用户要看历史报告可引导去报告页或深度分析报告会话。",
        }
    if status == "result_missing":
        return {
            "user_visible_summary": "深度报告任务已结束，但没有查到对应的新报告结果。",
            "model_guidance": "不要编造报告内容；说明暂时没有查到本次新报告，可引导稍后重试或去深度报告会话继续处理。",
        }
    if status == "not_started":
        if image_phase in ACTIVE_STATUSES or image_phase == "asset_available":
            return {
                "user_visible_summary": "深度报告还没有开始生成，基础图片分析还在前置处理中。",
                "model_guidance": (
                    "不要说深度报告已经安排、已经生成，或“小精灵还没出发”这种容易误解的话。"
                    "请说明现在还在等基础图片分析完成；等图片分析和画像同步完成后，"
                    "如果用户仍想生成报告，需要再次调用 deep_report_chat。"
                ),
            }
        if image_phase == "profile_sync_pending":
            return {
                "user_visible_summary": "深度报告还没有开始生成，图片画像正在同步到用户档案。",
                "model_guidance": (
                    "不要说深度报告已经安排或已经生成；请说明基础分析已有结果，"
                    "但画像还在同步，完成后才能生成深度报告。"
                ),
            }
        if image_phase == "profile_sync_failed":
            return {
                "user_visible_summary": "深度报告还没有开始生成，最新图片画像同步失败了。",
                "model_guidance": "不要编造报告；说明当前前置同步失败，可引导稍后重试或重新上传清晰正脸照。",
            }
        if image_phase == "failed":
            return {
                "user_visible_summary": "深度报告还没有开始生成，最近一次图片分析没有成功。",
                "model_guidance": "不要编造报告；说明需要先重新上传清晰正脸照，等基础分析完成后再生成深度报告。",
            }
        if image_phase == "no_photo":
            return {
                "user_visible_summary": "深度报告还没有开始生成，因为还没有可用的皮肤照片。",
                "model_guidance": "不要编造报告；如果用户想生成报告，请温柔引导上传一张清晰正脸照。",
            }
    return {
        "user_visible_summary": "还没有查到正在生成或已完成的深度报告。",
        "model_guidance": "不要编造报告；如果用户是在问进度，就说明当前没有新报告任务；如果用户明确要生成报告，再调用 deep_report_chat 让 gate 判断前置条件。",
    }


def _skin_diary_guidance(status: str) -> dict[str, str]:
    if status in ACTIVE_STATUSES:
        return {
            "user_visible_summary": "肌肤日记还在生成中。",
            "model_guidance": "告诉用户日记还在生成，可以先继续聊当前关注；不要重复触发生成。",
        }
    if status == "failed":
        return {
            "user_visible_summary": "最近一次肌肤日记生成失败。",
            "model_guidance": "说明暂时没成功，并引导去肌肤日记会话框继续处理。",
        }
    if status == "succeeded":
        return {
            "user_visible_summary": "肌肤日记已经生成。",
            "model_guidance": "引导用户去肌肤日记会话框查看；可以基于 latest_result 摘要简短说明。",
        }
    if status == "historical_available":
        return {
            "user_visible_summary": "当前没有查到正在生成或刚完成的新肌肤日记，但有历史肌肤日记可查看。",
            "model_guidance": "不要说本次肌肤日记已经好了；说明当前没有新日记任务，如用户要看历史日记可引导去肌肤日记会话框。",
        }
    if status == "result_missing":
        return {
            "user_visible_summary": "肌肤日记任务已结束，但没有查到对应的新日记结果。",
            "model_guidance": "不要编造日记内容；说明暂时没有查到本次新日记，可引导稍后重试或去肌肤日记会话继续处理。",
        }
    return {
        "user_visible_summary": "还没有查到正在生成或已完成的肌肤日记。",
        "model_guidance": "不要编造日记；如用户明确要日记，按阶段规则决定是否转交肌肤日记助手。",
    }


def _fmt(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M:%S")
    return stringify_time(value) or str(value)
