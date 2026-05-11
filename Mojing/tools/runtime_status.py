"""Runtime status query tool for Mojing async business tasks."""

from __future__ import annotations

import json
from datetime import datetime
from typing import TYPE_CHECKING, Any

from simpleclaw.tools.base import Tool, ToolResult
from Mojing.harness.readiness.base import ACTIVE_STATUSES, stringify_time
from Mojing.harness.readiness.image_analysis import ImageAnalysisReadiness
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
        elif phase in {"user_md_synced", "profile_available"}:
            status = "succeeded"

        payload = {
            "ok": True,
            "target": "image_analysis",
            "status": status or "unknown",
            "phase": phase,
            **_image_consistency(task_status=task_status, phase=phase),
            "latest_task": _task_view(latest_task),
            "latest_image_job": _image_job_view(readiness.latest_job),
            "latest_profile": _profile_view(latest_profile),
        }
        payload.update(_image_guidance(status=status, phase=phase))
        return payload

    async def _deep_report_status(self, tenant_key: str) -> dict[str, Any]:
        latest_task = await self._latest_task(tenant_key, MojingTaskType.DEEP_RESEARCH)
        latest_report = None
        if self._deep_report_repo is not None:
            latest_report = await self._deep_report_repo.find_latest(tenant_key)
            report_user_id = _payload_user_id(latest_task)
            if latest_report is None and report_user_id and report_user_id != tenant_key:
                latest_report = await self._deep_report_repo.find_latest(report_user_id)

        task_status = _status_of(latest_task)
        if latest_report is not None:
            status = "succeeded"
        elif task_status in ACTIVE_STATUSES:
            status = task_status
        elif task_status == "failed":
            status = "failed"
        elif task_status == "succeeded":
            status = "result_missing"
        elif latest_task is not None:
            status = task_status or "unknown"
        else:
            status = "not_started"

        payload = {
            "ok": True,
            "target": "deep_report",
            "status": status,
            **_result_consistency(
                task_status=task_status,
                has_result=latest_report is not None,
                result_name="report",
            ),
            "latest_task": _task_view(latest_task),
            "latest_report": _report_view(latest_report),
        }
        payload.update(_deep_report_guidance(status))
        return payload

    async def _skin_diary_status(self, tenant_key: str) -> dict[str, Any]:
        latest_task = await self._latest_task(tenant_key, MojingTaskType.SKIN_DIARY_GENERATION)
        latest_result = None
        if self._skin_diary_result_repo is not None:
            latest_result = await self._skin_diary_result_repo.get_latest(tenant_key)

        task_status = _status_of(latest_task)
        if latest_result is not None:
            status = "succeeded"
        elif task_status in ACTIVE_STATUSES:
            status = task_status
        elif task_status == "failed":
            status = "failed"
        elif task_status == "succeeded":
            status = "result_missing"
        elif latest_task is not None:
            status = task_status or "unknown"
        else:
            status = "not_started"

        payload = {
            "ok": True,
            "target": "skin_diary",
            "status": status,
            **_result_consistency(
                task_status=task_status,
                has_result=latest_result is not None,
                result_name="skin_diary_result",
            ),
            "latest_task": _task_view(latest_task),
            "latest_result": _skin_diary_view(latest_result),
        }
        payload.update(_skin_diary_guidance(status))
        return payload

    async def _all_recent_status(self, tenant_key: str) -> dict[str, Any]:
        tasks = []
        if self._runtime_task_repo is not None:
            tasks = await self._runtime_task_repo.list_recent(tenant_key=tenant_key, limit=8)
        return {
            "ok": True,
            "target": "all_recent",
            "status": "available" if tasks else "empty",
            "recent_tasks": [_task_view(task) for task in tasks],
            "user_visible_summary": "我查到了最近任务。" if tasks else "我这边暂时没查到最近的后台任务。",
            "model_guidance": (
                "根据 recent_tasks 选择用户真正关心的任务回答；不要逐条暴露内部 task_id。"
                if tasks else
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
    return str((task or {}).get("status") or "").strip().lower()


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


def _image_job_view(job: dict[str, Any] | None) -> dict[str, Any] | None:
    if not job:
        return None
    return {
        "job_id": job.get("job_id"),
        "status": job.get("status"),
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
    return {
        "report_id": report.get("report_id"),
        "status": report.get("status"),
        "create_time": _fmt(report.get("create_time")),
        "update_time": _fmt(report.get("update_time")),
        "summary": report.get("summary"),
    }


def _skin_diary_view(result: dict[str, Any] | None) -> dict[str, Any] | None:
    if not result:
        return None
    return {
        "state": result.get("state"),
        "summary": result.get("summary"),
        "diary_date": result.get("diary_date"),
        "diary_slot": result.get("diary_slot"),
        "create_time": result.get("create_time"),
        "analyzed_at": result.get("analyzed_at"),
    }


def _image_consistency(*, task_status: str, phase: str) -> dict[str, str]:
    business_done = phase in {"profile_available", "user_md_synced"}
    business_active = phase in {"queued", "running", "triggered"}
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
    if status in ACTIVE_STATUSES or phase in {"uploaded", "stored"}:
        return {
            "user_visible_summary": "图片分析还没有完成。",
            "model_guidance": "不要编造图片分析结果；可以告诉用户还在处理中，或引导她稍后再问。",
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


def _deep_report_guidance(status: str) -> dict[str, str]:
    if status in ACTIVE_STATUSES:
        return {
            "user_visible_summary": "深度报告还在生成中。",
            "model_guidance": "告诉用户报告还在生成，不要重复触发，也不要编造报告内容。",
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
    return {
        "user_visible_summary": "还没有查到正在生成或已完成的深度报告。",
        "model_guidance": "不要编造报告；如用户明确要报告，先判断前置条件再调用 deep_report_chat。",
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
