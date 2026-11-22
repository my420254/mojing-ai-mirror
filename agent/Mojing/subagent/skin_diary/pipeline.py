"""基于任务行表断点恢复的 4 步轻量化肌肤日记（SkinDiary）步进生成流水线。"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any


class SimulatedSkinDiaryCrashError(RuntimeError):
    """在单元测试中用于精准模拟 Worker 在某一步骤执行前崩溃的受控故障注入异常。"""


async def run_skin_diary_pipeline(
    *,
    task_id: str,
    user_id: str,
    diary_date: str | None = None,
    user_md: str = "",
    source_image_url: str = "",
    latest_analysis: dict[str, Any] | None = None,
    cabinet_products: list[dict[str, Any]] | None = None,
    weather_summary: str = "",
    db: Any | None = None,
    task_row_store: Any | None = None,
    crash_before_step: str | None = None,
) -> dict[str, Any]:
    """运行或从断点恢复 4 步肌肤日记生成流水线；各阶段中间进度实时落盘至任务行记录。"""
    state: dict[str, Any] | None = None
    if task_row_store is not None and hasattr(task_row_store, "load_step_state"):
        state = await task_row_store.load_step_state(task_id)

    if state is None:
        state = {
            "task_id": task_id,
            "user_id": user_id,
            "diary_date": diary_date or datetime.now(UTC).strftime("%Y-%m-%d"),
            "user_md": user_md,
            "source_image_url": source_image_url,
            "latest_analysis": latest_analysis or {},
            "cabinet_products": list(cabinet_products or []),
            "weather_summary": weather_summary,
            "executed_steps": [],
            "re_retrieve_count": 0,
        }

    async def _save() -> None:
        if task_row_store is not None and hasattr(task_row_store, "save_step_state"):
            await task_row_store.save_step_state(task_id, state)

    executed: list[str] = list(state.get("executed_steps") or [])

    if "plan" not in executed:
        if crash_before_step == "plan":
            raise SimulatedSkinDiaryCrashError("crash before plan")
        state["plan"] = {
            "focus": "今日肤况记录、早晚护理步骤与耐受提示",
            "sub_questions": [
                "今日自拍肤况信号",
                "今日天气与柜内可用产品",
                "过敏与禁忌边界",
            ],
        }
        executed.append("plan")
        state["executed_steps"] = executed
        await _save()

    while True:
        if "retrieve" not in executed or state.get("needs_re_retrieve"):
            if crash_before_step == "retrieve":
                raise SimulatedSkinDiaryCrashError("crash before retrieve")
            state["needs_re_retrieve"] = False
            state["evidence"] = {
                "analysis": state.get("latest_analysis") or {},
                "weather": state.get("weather_summary") or "",
                "cabinet": list(state.get("cabinet_products") or []),
                "user_md": state.get("user_md") or "",
            }
            executed.append("retrieve")
            state["executed_steps"] = executed
            await _save()

        if "conflict_check" not in executed or state.get("needs_re_check"):
            if crash_before_step == "conflict_check":
                raise SimulatedSkinDiaryCrashError("crash before conflict_check")
            state["needs_re_check"] = False
            um = str(state.get("user_md") or "")
            constraints: list[str] = []
            if any(k in um for k in ("孕期", "怀孕", "哺乳")):
                constraints.append("孕期/哺乳期禁用维A酸/A醇及高浓度水杨酸")
            if "酒精" in um:
                constraints.append("避开高浓度酒精配方")
            state["constraints"] = constraints
            executed.append("conflict_check")
            state["executed_steps"] = executed
            await _save()
            if (
                constraints
                and int(state.get("re_retrieve_count") or 0) < 1
                and "孕期" in um
            ):
                state["re_retrieve_count"] = (
                    int(state.get("re_retrieve_count") or 0) + 1
                )
                state["needs_re_retrieve"] = True
                state["needs_re_check"] = True
                continue
        break

    if "write_tabs" not in executed:
        if crash_before_step == "write_tabs":
            raise SimulatedSkinDiaryCrashError("crash before write_tabs")
        diary_id = f"sd-{uuid.uuid4().hex[:12]}"
        constraints = list(state.get("constraints") or [])
        tips = constraints[:4] if constraints else ["温和洁面后注意保湿与防晒"]
        morning = [{"title": "温和洁面"}, {"title": "舒缓保湿"}, {"title": "日间防晒"}]
        evening = [{"title": "温和清洁"}, {"title": "屏障修护保湿"}]
        summary = "今日肤况记录已整理，早晚护理已结合个人耐受与禁忌约束。"
        diary_row = {
            "diary_id": diary_id,
            "user_id": user_id,
            "task_id": task_id,
            "diary_date": state["diary_date"],
            "title": f"{state['diary_date']} 肌肤日记",
            "summary": summary,
            "morning_routine_json": morning,
            "evening_routine_json": evening,
            "skincare_tips_json": [{"label": t} for t in tips],
            "skin_image_url": state.get("source_image_url") or "",
            "payload_json": {
                "state": "stable",
                "stateLabel": "维稳",
                "summary": summary,
                "morningSteps": morning,
                "eveningSteps": evening,
                "chips": [{"label": t} for t in tips],
                "sourceImageUrls": [state["source_image_url"]]
                if state.get("source_image_url")
                else [],
            },
        }
        state["diary_id"] = diary_id
        state["diary_data"] = diary_row
        executed.append("write_tabs")
        state["executed_steps"] = executed
        await _save()

    return state
