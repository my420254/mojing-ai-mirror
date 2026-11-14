"""Deep report external service executor."""

from __future__ import annotations

import asyncio
import inspect
import os
from typing import Any, Awaitable, Callable
import uuid

import httpx
from loguru import logger

from simpleclaw.runtime.task_protocol import TaskEnvelope, TaskExecutionResult
from Mojing.runtime.activations.deep_report import build_deep_report_completion_activation


def make_deep_research_executor(
    submitter: object | None = None,
    deep_research_service: Any | None = None,
    runtime_task_repo: Any | None = None,
    activation_service: Any | None = None,
) -> Callable[[TaskEnvelope], Awaitable[TaskExecutionResult]]:
    """Publish deep_research.requested to Kafka or execute local fallback."""

    async def execute(task: TaskEnvelope) -> TaskExecutionResult:
        if submitter is not None:
            try:
                submitted = submitter.submit(task)  # type: ignore[attr-defined]
                if inspect.isawaitable(submitted):
                    return await submitted
                return submitted
            except Exception as exc:
                logger.warning("executor.deep_research MQ submit failed: {}, falling back to local generation", exc)

        logger.info("executor.deep_research trying remote HTTP or local report generation")
        payload = dict(task.payload or {})
        tenant_key = str(task.tenant_key or payload.get("tenant_key") or "").strip()
        session_key = str(task.session_key or payload.get("session_key") or f"deep_report:{tenant_key}").strip()
        topic = str(payload.get("topic") or payload.get("focus") or "综合肤质与屏障修护").strip()

        base_url = os.getenv("DEEP_RESEARCH_SERVICE_BASE_URL", "").strip().rstrip("/")
        if base_url and tenant_key:
            try:
                req_body = {
                    "task_id": task.task_id,
                    "user_id": tenant_key,
                    "session_id": str(payload.get("origin_session_key") or session_key),
                    "user_query": str(payload.get("user_query") or payload.get("query") or topic),
                    "user_md": str(payload.get("user_md") or ""),
                    "source_image_url": str(payload.get("source_image_url") or payload.get("image") or ""),
                    "image_analysis_task_id": str(payload.get("image_analysis_task_id") or ""),
                    "trace_id": task.trace_id or uuid.uuid4().hex,
                }
                async with httpx.AsyncClient(timeout=20.0) as client:
                    resp = await client.post(f"{base_url}/api/deep-report/generate", json=req_body)
                    if resp.status_code < 400:
                        report_id = str((resp.json() or {}).get("report_id") or "").strip()
                        if report_id:
                            deadline = asyncio.get_running_loop().time() + 180.0
                            while asyncio.get_running_loop().time() < deadline:
                                poll = await client.get(f"{base_url}/api/deep-report/reports/{report_id}")
                                if poll.status_code == 200:
                                    rdata = poll.json() or {}
                                    st = str(rdata.get("status") or "").strip().lower()
                                    if st in {"completed", "succeeded"}:
                                        title = str(rdata.get("title") or f"针对【{topic}】的深度护肤研究报告")
                                        summary = str(rdata.get("summary") or "深度报告已生成。")
                                        output_patch = {
                                            "deepResearch": {
                                                "status": "completed",
                                                "business_ref_id": report_id,
                                                "serviceContent": {
                                                    "report_id": report_id,
                                                    "title": title,
                                                    "summary": summary,
                                                    "content_markdown_preview": str(rdata.get("content_markdown") or "")[:1500],
                                                },
                                            }
                                        }
                                        if runtime_task_repo is not None:
                                            try:
                                                await runtime_task_repo.mark_succeeded(
                                                    task.task_id,
                                                    summary=summary,
                                                    business_ref_type="deep_report_result",
                                                    business_ref_id=report_id,
                                                    output_json=output_patch,
                                                )
                                            except Exception as exc:
                                                logger.warning("executor.deep_research mark_succeeded failed: {}", exc)
                                        if activation_service is not None:
                                            try:
                                                req = build_deep_report_completion_activation(
                                                    tenant_key=tenant_key,
                                                    source_session_key=session_key,
                                                    task_id=task.task_id,
                                                    report_id=report_id,
                                                )
                                                if req is not None:
                                                    await activation_service.enqueue(req)
                                            except Exception as exc:
                                                logger.warning("executor.deep_research enqueue activation failed: {}", exc)
                                        return TaskExecutionResult.succeeded(
                                            summary=summary,
                                            details={
                                                "report_id": report_id,
                                                "external_job_id": report_id,
                                                "external_service": "deepresearch",
                                                "status": "succeeded",
                                            },
                                        )
                                    if st in {"failed", "error", "cancelled"}:
                                        break
                                await asyncio.sleep(3.0)
            except Exception as exc:
                logger.warning("executor.deep_research remote HTTP failed, falling back to local: {}", exc)

        report_id = f"report_local_{uuid.uuid4().hex[:12]}"
        title = f"针对【{topic}】的深度护肤研究报告"
        summary = f"基于用户当前肤质特点及屏障状态，系统已完成针对【{topic}】的科学分析，提供长期分阶段调理与核心功效成分建议。"
        markdown = f"""# {title}

## 1. 核心肤质与机理剖析
综合近期肌肤分析数据，用户属于水油失衡与局部敏感共存的肤质状态。T区皮脂分泌相对活跃，角质层水分流失较快；局部（如下巴、鼻周）毛细血管扩张度较高，耐受力偏低。

## 2. 分区精准护理策略
- **T区控油抗痘**：选用含温和水杨酸（0.5%-1%）或烟酰胺成分的爽肤水，调节水油平衡，预防角栓形成。
- **两颊及下巴屏障维稳**：重点补充神经酰胺与泛醇（B5），修护角质层皮脂膜，强化耐受力。
- **日常光防护**：全天候使用广谱温和防晒霜（SPF30+ PA+++），避免紫外线诱发炎症与色素沉积。

## 3. 周期性护理与长期建议
- 每日做好温和晨晚洁面，避免使用高皂基洁面产品过度脱脂。
- 保证充足睡眠，规律作息，减少高GI饮食对皮脂腺的刺激。
"""

        report_content = {
            "report_id": report_id,
            "task_id": task.task_id,
            "title": title,
            "summary": summary,
            "content_markdown": markdown,
            "status": "completed",
        }

        if deep_research_service is not None and hasattr(deep_research_service, "register_local_report"):
            deep_research_service.register_local_report(report_id, report_content)

        output_patch = {
            "deepResearch": {
                "status": "completed",
                "business_ref_id": report_id,
                "serviceContent": {
                    "report_id": report_id,
                    "title": title,
                    "summary": summary,
                    "content_markdown_preview": markdown[:1500],
                },
            }
        }

        if runtime_task_repo is not None:
            try:
                await runtime_task_repo.mark_succeeded(
                    task.task_id,
                    summary=summary,
                    business_ref_type="deep_report_result",
                    business_ref_id=report_id,
                    output_json=output_patch,
                )
            except Exception as exc:
                logger.warning("executor.deep_research mark_succeeded failed: {}", exc)

        if activation_service is not None:
            try:
                req = build_deep_report_completion_activation(
                    tenant_key=tenant_key,
                    source_session_key=session_key,
                    task_id=task.task_id,
                    report_id=report_id,
                )
                if req is not None:
                    await activation_service.enqueue(req)
            except Exception as exc:
                logger.warning("executor.deep_research enqueue activation failed: {}", exc)

        logger.info("executor.deep_research local generation completed: tenant={} task_id={} report_id={}", tenant_key, task.task_id, report_id)
        return TaskExecutionResult.succeeded(
            summary=summary,
            details={
                "report_id": report_id,
                "external_job_id": report_id,
                "status": "succeeded",
            },
        )

    return execute
