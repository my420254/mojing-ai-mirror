"""定时计划任务工具：cron_schedule / cron_list / cron_remove。

运行时优先通过 LangGraph / ToolExecutionRuntime 的 'InjectedToolArg'('tenant_key'、'session_key')
每轮无状态注入租户上下文，避免共享工具实例的可变状态串租户；同时保留 'set_context()' 作为旧调用方回退。
"""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Annotated, Any, Literal

from loguru import logger
from pydantic import BaseModel, Field, PrivateAttr, field_validator

from Mojing.storage.cron_repo import CronRepository
from Mojing.tools.base import InjectedToolArg, Tool, ToolResult
from Mojing.utils.cron_time import next_cron_run, now_local, parse_datetime

_MAX_INTERVAL_SECONDS = 365 * 86400


class CronScheduleArgs(BaseModel):
    task: str = Field(
        ..., description="Instruction for the agent to execute when the reminder fires"
    )
    mode: Literal["once", "interval", "cron"] = Field(
        ...,
        description=(
            "Schedule mode: 'once' (specific future ISO datetime -> provide run_at), "
            "'interval' (repeat every N seconds -> provide interval_s >= 1), "
            "or 'cron' (standard 5-field cron expression -> provide cron_expr)."
        ),
    )
    run_at: str | None = Field(
        default=None,
        description="Required when mode='once': future ISO 8601 datetime computed from current system time, e.g. '2026-05-01T08:00:00'",
    )
    interval_s: int | None = Field(
        default=None,
        description=f"Required when mode='interval': interval in seconds (1..{_MAX_INTERVAL_SECONDS}; e.g. 86400 = daily)",
    )
    cron_expr: str | None = Field(
        default=None,
        description="Required when mode='cron': standard 5-field cron expression, e.g. '0 21 * * *' (daily at 21:00)",
    )
    tenant_key: Annotated[str, InjectedToolArg] = Field(default="")
    session_key: Annotated[str, InjectedToolArg] = Field(default="")

    @field_validator("interval_s", mode="before")
    @classmethod
    def _reject_bool_interval(cls, value: Any) -> Any:
        if isinstance(value, bool):
            raise ValueError("interval_s must be an integer, not boolean")
        return value


class CronListArgs(BaseModel):
    tenant_key: Annotated[str, InjectedToolArg] = Field(default="")


class CronRemoveArgs(BaseModel):
    job_id: str = Field(..., description="The job ID to cancel (from cron_list)")
    tenant_key: Annotated[str, InjectedToolArg] = Field(default="")


def _fail_payload(code: str, **extra: Any) -> ToolResult:
    body = {"ok": False, "error": code, **extra}
    return ToolResult(content=json.dumps(body, ensure_ascii=False), ok=False)


_IMMEDIATE_DEVICE_CONTROL_TERMS = (
    "调灯光",
    "调整灯光",
    "调亮",
    "调暗",
    "调整魔镜",
    "魔镜灯光",
    "魔镜的光亮",
    "魔镜光亮",
    "灯光亮度",
    "调色温",
    "开灯",
    "关灯",
    "补光灯",
)
_EXPLICIT_REMINDER_TERMS = ("提醒", "闹钟", "定时", "每天", "每晚", "每周", "明早", "今晚")


class CronScheduleTool(Tool):
    """统一提醒与定时调度工具：支持一次性定时(once)、固定间隔(interval)与 Cron 表达式模式。"""

    name = "cron_schedule"
    description = (
        "Schedule a future reminder or recurring follow-up ONLY when the user explicitly asks for a timed reminder. "
        "NEVER use this tool to control mirror hardware/lights or fulfill immediate non-scheduled requests. "
        "Choose mode='once' (with future ISO run_at), mode='interval' (with positive interval_s), "
        "or mode='cron' (with 5-field cron_expr). Always confirm schedules against current system time."
    )
    args_schema = CronScheduleArgs
    read_only = False
    concurrency_safe = False
    cacheable = False
    invalidates_tools = ["cron_list"]

    _repo: CronRepository = PrivateAttr()
    _tenant_key: str = PrivateAttr(default="")
    _session_key: str = PrivateAttr(default="")

    def __init__(self, repo: CronRepository) -> None:
        super().__init__()
        self._repo = repo

    def set_context(
        self, *, tenant_key: str = "", session_key: str = "", **_: Any
    ) -> None:
        self._tenant_key = tenant_key
        self._session_key = session_key

    async def execute(
        self,
        task: str,
        mode: Literal["once", "interval", "cron"],
        run_at: str | None = None,
        interval_s: int | None = None,
        cron_expr: str | None = None,
        tenant_key: str = "",
        session_key: str = "",
        **_: Any,
    ) -> ToolResult:
        eff_tenant = str(tenant_key or self._tenant_key or "").strip()
        eff_session = str(session_key or self._session_key or "").strip()
        if not eff_tenant:
            return _fail_payload(
                "missing_tenant_key", next_step="缺少租户上下文，请稍后重试。"
            )

        clean_task = str(task or "").strip()
        if not clean_task:
            return _fail_payload(
                "task_required", next_step="请提供具体的提醒内容 task。"
            )

        run_at_str = (
            str(run_at).strip() if run_at is not None and str(run_at).strip() else None
        )
        cron_str = (
            str(cron_expr).strip()
            if cron_expr is not None and str(cron_expr).strip()
            else None
        )

        if isinstance(interval_s, bool):
            return _fail_payload(
                "invalid_interval_s",
                next_step="interval_s 必须是正整数秒数，不能是布尔值。",
            )

        if mode == "once":
            if interval_s is not None or cron_str is not None:
                return _fail_payload(
                    "conflicting_schedule_fields",
                    next_step="mode='once' 时只需传 run_at，不要同时传 interval_s 或 cron_expr。",
                )
            if not run_at_str:
                return _fail_payload(
                    "missing_run_at",
                    next_step="mode='once' 必须提供未来 ISO 8601 时间字符串 run_at（如 '2026-06-01T08:00:00'）。",
                )
            dt = parse_datetime(run_at_str)
            if dt is None:
                return _fail_payload(
                    "invalid_run_at",
                    run_at=run_at_str,
                    next_step="请使用 ISO 8601 日期时间格式（如 '2026-06-01T08:00:00'），包含日期与时分。",
                )
            now = now_local()
            if dt <= now:
                return _fail_payload(
                    "run_at_in_past",
                    run_at=run_at_str,
                    current_time=now.strftime("%Y-%m-%d %H:%M:%S"),
                    next_step="run_at 必须严格晚于当前时间，请重新换算未来时间后再调用。",
                )
            if (
                (dt - now) <= timedelta(minutes=10)
                and any(term in clean_task for term in _IMMEDIATE_DEVICE_CONTROL_TERMS)
                and not any(term in clean_task for term in _EXPLICIT_REMINDER_TERMS)
            ):
                return _fail_payload(
                    "cron_not_for_device_control",
                    next_step=(
                        "cron_schedule 仅用于用户明确要求的未来定时提醒，不能用来代替实时硬件调灯。"
                        "若当前工具列表有 device_command 请直接调用；若无，请如实告知用户当前未连接可控制的魔镜设备。"
                    ),
                )
            try:
                job_id = await self._repo.add(
                    tenant_key=eff_tenant,
                    session_key=eff_session,
                    cron_type="once",
                    task=clean_task,
                    run_at=dt,
                )
            except Exception as exc:
                logger.warning(
                    "cron_schedule(once) failed tenant={} err={}", eff_tenant, exc
                )
                return _fail_payload("cron_persist_failed", detail=str(exc))
            logger.info(
                "cron_schedule(once): tenant={} run_at={} job_id={}",
                eff_tenant,
                dt,
                job_id,
            )
            return ToolResult(
                content=json.dumps(
                    {
                        "ok": True,
                        "mode": "once",
                        "job_id": job_id,
                        "task": clean_task,
                        "run_at": dt.strftime("%Y-%m-%d %H:%M:%S"),
                        "message_focus": "已设置提醒：自然确认具体时间和事项，不要暴露 job_id。",
                    },
                    ensure_ascii=False,
                ),
                ok=True,
            )

        if mode == "interval":
            if run_at_str is not None or cron_str is not None:
                return _fail_payload(
                    "conflicting_schedule_fields",
                    next_step="mode='interval' 时只需传 interval_s，不要同时传 run_at 或 cron_expr。",
                )
            if (
                interval_s is None
                or interval_s <= 0
                or interval_s > _MAX_INTERVAL_SECONDS
            ):
                return _fail_payload(
                    "invalid_interval_s",
                    interval_s=interval_s,
                    next_step=f"interval_s 必须是 1 到 {_MAX_INTERVAL_SECONDS} 之间的正整数（秒）。",
                )
            next_run = now_local() + timedelta(seconds=interval_s)
            try:
                job_id = await self._repo.add(
                    tenant_key=eff_tenant,
                    session_key=eff_session,
                    cron_type="interval",
                    task=clean_task,
                    run_at=next_run,
                    interval_s=interval_s,
                )
            except Exception as exc:
                logger.warning(
                    "cron_schedule(interval) failed tenant={} err={}", eff_tenant, exc
                )
                return _fail_payload("cron_persist_failed", detail=str(exc))
            logger.info(
                "cron_schedule(interval): tenant={} interval_s={} job_id={}",
                eff_tenant,
                interval_s,
                job_id,
            )
            return ToolResult(
                content=json.dumps(
                    {
                        "ok": True,
                        "mode": "interval",
                        "job_id": job_id,
                        "task": clean_task,
                        "interval_s": interval_s,
                        "next_run_at": next_run.strftime("%Y-%m-%d %H:%M:%S"),
                        "message_focus": "已设置周期提醒：自然确认周期和事项，不要暴露 job_id。",
                    },
                    ensure_ascii=False,
                ),
                ok=True,
            )

        if mode == "cron":
            if run_at_str is not None or interval_s is not None:
                return _fail_payload(
                    "conflicting_schedule_fields",
                    next_step="mode='cron' 时只需传 cron_expr，不要同时传 run_at 或 interval_s。",
                )
            if not cron_str:
                return _fail_payload(
                    "missing_cron_expr",
                    next_step="mode='cron' 必须提供标准 5 字段 cron_expr（如 '0 21 * * *'）。",
                )
            next_run = next_cron_run(cron_str)
            if next_run is None:
                return _fail_payload(
                    "invalid_cron_expr",
                    cron_expr=cron_str,
                    next_step="请传入合法的标准 5 字段 cron 表达式，如 '0 21 * * *'（分 时 日 月 周）。",
                )
            try:
                job_id = await self._repo.add(
                    tenant_key=eff_tenant,
                    session_key=eff_session,
                    cron_type="cron",
                    task=clean_task,
                    run_at=next_run,
                    cron_expr=cron_str,
                )
            except Exception as exc:
                logger.warning(
                    "cron_schedule(cron) failed tenant={} err={}", eff_tenant, exc
                )
                return _fail_payload("cron_persist_failed", detail=str(exc))
            logger.info(
                "cron_schedule(cron): tenant={} expr={} job_id={}",
                eff_tenant,
                cron_str,
                job_id,
            )
            return ToolResult(
                content=json.dumps(
                    {
                        "ok": True,
                        "mode": "cron",
                        "job_id": job_id,
                        "task": clean_task,
                        "cron_expr": cron_str,
                        "next_run_at": next_run.strftime("%Y-%m-%d %H:%M:%S"),
                        "message_focus": "已设置定时提醒：自然确认时间和事项，不要暴露 job_id。",
                    },
                    ensure_ascii=False,
                ),
                ok=True,
            )

        return _fail_payload(
            "invalid_mode",
            mode=mode,
            next_step="mode 必须是 'once'、'interval' 或 'cron' 之一。",
        )


class CronListTool(Tool):
    name = "cron_list"
    description = "List all active scheduled tasks for the current user."
    args_schema = CronListArgs
    read_only = True
    concurrency_safe = True
    cacheable = False

    _repo: CronRepository = PrivateAttr()
    _tenant_key: str = PrivateAttr(default="")

    def __init__(self, repo: CronRepository) -> None:
        super().__init__()
        self._repo = repo

    def set_context(self, *, tenant_key: str = "", **_: Any) -> None:
        self._tenant_key = tenant_key

    async def execute(self, tenant_key: str = "", **_: Any) -> ToolResult:
        eff_tenant = str(tenant_key or self._tenant_key or "").strip()
        if not eff_tenant:
            return _fail_payload("missing_tenant_key")
        try:
            jobs = await self._repo.list_by_tenant(eff_tenant)
        except Exception as exc:
            logger.warning("cron_list failed tenant={} err={}", eff_tenant, exc)
            return _fail_payload("cron_list_failed", detail=str(exc))
        return ToolResult(
            content=json.dumps({"ok": True, "jobs": jobs}, ensure_ascii=False), ok=True
        )


class CronRemoveTool(Tool):
    name = "cron_remove"
    description = (
        "Cancel a scheduled task by its job ID. Get the ID from cron_list first."
    )
    args_schema = CronRemoveArgs
    read_only = False
    concurrency_safe = False
    cacheable = False
    invalidates_tools = ["cron_list"]

    _repo: CronRepository = PrivateAttr()
    _tenant_key: str = PrivateAttr(default="")

    def __init__(self, repo: CronRepository) -> None:
        super().__init__()
        self._repo = repo

    def set_context(self, *, tenant_key: str = "", **_: Any) -> None:
        self._tenant_key = tenant_key

    async def execute(self, job_id: str, tenant_key: str = "", **_: Any) -> ToolResult:
        eff_tenant = str(tenant_key or self._tenant_key or "").strip()
        clean_id = str(job_id or "").strip()
        if not eff_tenant:
            return _fail_payload("missing_tenant_key")
        if not clean_id:
            return _fail_payload(
                "missing_job_id", next_step="请先调用 cron_list 确认要取消的 job_id。"
            )
        try:
            removed = await self._repo.remove(clean_id, tenant_key=eff_tenant)
        except Exception as exc:
            logger.warning(
                "cron_remove failed tenant={} job_id={} err={}",
                eff_tenant,
                clean_id,
                exc,
            )
            return _fail_payload("cron_remove_failed", job_id=clean_id, detail=str(exc))
        if not removed:
            return ToolResult(
                content=json.dumps(
                    {
                        "ok": False,
                        "removed": False,
                        "job_id": clean_id,
                        "next_step": "请先调用 cron_list 查询当前有效任务，确认正确的 job_id 后再取消。",
                    },
                    ensure_ascii=False,
                ),
                ok=False,
            )
        return ToolResult(
            content=json.dumps(
                {"ok": True, "removed": True, "job_id": clean_id}, ensure_ascii=False
            ),
            ok=True,
        )


class ManageReminderArgs(BaseModel):
    action: Literal["create", "list", "delete"] = Field(
        ...,
        description="create=创建定时提醒；list=查看已有提醒列表；delete=取消或删除提醒。",
    )
    task: str | None = Field(default=None, description="提醒内容（action=create 时必填）。")
    schedule_type: Literal["delay", "cron", "once"] | None = Field(
        default=None, description="调度方式（action=create 时使用）。"
    )
    delay_seconds: int | None = Field(default=None, description="相对延迟秒数。")
    cron_expr: str | None = Field(default=None, description="5 段 Cron 表达式。")
    run_at: str | None = Field(default=None, description="单次绝对时间 ISO8601。")
    job_id: str | None = Field(default=None, description="提醒 ID（action=delete 时必填）。")
    tenant_key: Annotated[str, InjectedToolArg] = Field(default="")
    session_key: Annotated[str, InjectedToolArg] = Field(default="")
    user_confirmed: Annotated[bool, InjectedToolArg] = Field(default=False)
    prompt_surface: Annotated[str, InjectedToolArg] = Field(default="")


class ManageReminderTool(Tool):
    """合并后的单一提醒管理工具（create/list/delete），受 Skill 抽屉按需解锁与确认门禁约束。"""

    name = "manage_reminder"
    description = (
        "统一管理用户的护肤定时提醒（创建 create、查询 list、取消 delete）。"
        "创建或删除提醒前必须先向用户确认内容与时间。"
    )
    args_schema = ManageReminderArgs
    read_only = False
    should_defer = True
    tool_category = "sync_write"
    risk_level = "medium"

    def __init__(self, cron_repo: Any) -> None:
        self._cron_repo = cron_repo
        self._create_tool = CronScheduleTool(cron_repo)
        self._list_tool = CronListTool(cron_repo)
        self._delete_tool = CronRemoveTool(cron_repo)

    def concurrency_safe_for(self, params: dict[str, Any]) -> bool:
        return str((params or {}).get("action") or "").strip().lower() == "list"

    async def execute(
        self,
        *,
        action: str,
        task: str | None = None,
        schedule_type: str | None = None,
        delay_seconds: int | None = None,
        cron_expr: str | None = None,
        run_at: str | None = None,
        job_id: str | None = None,
        tenant_key: str = "",
        session_key: str = "",
        user_confirmed: bool = False,
        prompt_surface: str = "",
        **kwargs: Any,
    ) -> ToolResult:
        act = str(action or "").strip().lower()
        if act == "list":
            return await self._list_tool.execute(tenant_key=tenant_key, **kwargs)
        if act == "delete":
            return await self._delete_tool.execute(
                job_id=str(job_id or ""), tenant_key=tenant_key, **kwargs
            )
        if act == "create":
            mode_map = {
                "delay": "interval",
                "interval": "interval",
                "cron": "cron",
                "once": "once",
            }
            mode = mode_map.get(str(schedule_type or "delay").strip().lower(), "interval")
            return await self._create_tool.execute(
                task=str(task or ""),
                mode=mode,
                interval_s=delay_seconds,
                cron_expr=cron_expr,
                run_at=run_at,
                tenant_key=tenant_key,
                session_key=session_key,
                **kwargs,
            )
        return ToolResult(
            content=json.dumps(
                {"ok": False, "error": f"unsupported manage_reminder action: {act}"},
                ensure_ascii=False,
            ),
            ok=False,
        )
