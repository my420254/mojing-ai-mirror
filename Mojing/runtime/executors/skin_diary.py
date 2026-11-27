"""对接真实外部 SkinDiary 服务(支持 Kafka MQ 或 HTTP 直连)的肌肤日记生成任务执行器。"""

from __future__ import annotations

import asyncio
import json
import os
import uuid
from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from loguru import logger

from Mojing.rag.external_report_ingestor import (
    format_skin_diary_markdown,
    ingest_external_report_to_personal_rag,
)
from Mojing.rag.personal_rag_store import PersonalRagStore
from Mojing.runtime.activations import build_skin_diary_completion_activation
from Mojing.runtime.executors.deep_report import (
    _ensure_external_skin_analysis,
    _resolve_reachable_image_url,
    _update_backend_task,
)
from Mojing.runtime.task_protocol import TaskEnvelope, TaskExecutionResult
from Mojing.services._pg_helpers import is_uuid, parse_json_list


def make_skin_diary_generation_executor(
    *,
    mq_submitter: Any | None = None,
    skin_diary_service: Any | None = None,
    runtime_task_repo: Any | None = None,
    activation_service: Any | None = None,
    diary_generator: Callable[..., Awaitable[Any]] | None = None,
    personal_rag_store: PersonalRagStore | None = None,
) -> Callable[[TaskEnvelope], Awaitable[TaskExecutionResult]]:
    """通过 Kafka MQ 投递 ''skin_diary.requested'' 或直连外部 SkinDiary HTTP 接口触发生成。"""

    async def execute(task: TaskEnvelope) -> TaskExecutionResult:
        if mq_submitter is not None:
            try:
                result = await mq_submitter.submit(task)
                logger.info(
                    "executor.skin_diary mq_published: tenant={} task_id={} msg_id={}",
                    task.tenant_key or task.payload.get("tenant_key") or "",
                    task.task_id,
                    (result.details or {}).get("msg_id") or "",
                )
                return result
            except Exception as exc:
                logger.warning(
                    "executor.skin_diary MQ publish failed (no local fallback): {}", exc
                )
                return TaskExecutionResult.failed(
                    str(exc),
                    summary=f"skin_diary MQ publish failed: {exc}",
                    details={"error_code": "MQ_SUBMIT_FAILED", "retryable": True},
                )

        return await _execute_external_skin_diary(
            task,
            skin_diary_service=skin_diary_service,
            runtime_task_repo=runtime_task_repo,
            activation_service=activation_service,
            diary_generator=diary_generator,
            personal_rag_store=personal_rag_store,
        )

    return execute


async def _execute_external_skin_diary(
    task: TaskEnvelope,
    *,
    skin_diary_service: Any | None,
    runtime_task_repo: Any | None,
    activation_service: Any | None,
    diary_generator: Callable[..., Awaitable[Any]] | None = None,
    personal_rag_store: PersonalRagStore | None = None,
) -> TaskExecutionResult:
    """调用外部 SkinDiary 服务(或测试注入生成器)，落盘写入 ''backend.skin_diaries'' 并自动通道 A 入库 PersonalRagStore。"""
    payload = dict(task.payload or {})
    tenant_key = str(task.tenant_key or payload.get("tenant_key") or "").strip()
    session_key = str(
        task.session_key or payload.get("session_key") or f"main:{tenant_key}"
    ).strip()
    diary_date = str(
        payload.get("diary_date")
        or datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%Y-%m-%d")
    ).strip()
    user_md = str(payload.get("user_md") or "").strip()
    source_task_id = str(payload.get("source_task_id") or "").strip()
    db = getattr(runtime_task_repo, "_db", None)

    latest_image_url = ""
    detected_at_dt: datetime | None = None
    if db is not None and hasattr(db, "acquire") and is_uuid(tenant_key):
        try:
            async with db.acquire() as conn:
                if not user_md:
                    doc_row = await conn.fetchrow(
                        "SELECT content_markdown FROM agent.agent_documents WHERE (tenant_key = $1 OR user_id = $1) AND document_name = 'USER.md' AND deleted = FALSE ORDER BY updated_at DESC LIMIT 1",
                        tenant_key,
                    )
                    if hasattr(doc_row, "get") and isinstance(
                        doc_row.get("content_markdown"), str
                    ):
                        user_md = doc_row["content_markdown"]
                sa_row = await conn.fetchrow(
                    """
                    SELECT task_id, image_url, created_at
                    FROM backend.skin_analyses
                    WHERE user_id = $1::uuid
                      AND deleted = FALSE
                      AND (created_at AT TIME ZONE 'Asia/Shanghai')::date = (NOW() AT TIME ZONE 'Asia/Shanghai')::date
                      AND COALESCE(payload_json::text, '') NOT LIKE '%未检测到面部%'
                      AND COALESCE(payload_json::text, '') NOT LIKE '%非面部自拍%'
                    ORDER BY created_at DESC
                    LIMIT 1
                    """,
                    tenant_key,
                )
                ma_row = await conn.fetchrow(
                    """
                    SELECT id::text AS asset_id, created_at
                    FROM backend.media_assets
                    WHERE user_id = $1::uuid
                      AND media_type = 'image'
                      AND source_type = 'device_capture'
                      AND (created_at AT TIME ZONE 'Asia/Shanghai')::date = (NOW() AT TIME ZONE 'Asia/Shanghai')::date
                      AND deleted = FALSE
                    ORDER BY created_at DESC
                    LIMIT 1
                    """,
                    tenant_key,
                )
            sa_ts = sa_row.get("created_at") if hasattr(sa_row, "get") else None
            ma_ts = ma_row.get("created_at") if hasattr(ma_row, "get") else None
            newer_photo = isinstance(ma_ts, datetime) and (
                not isinstance(sa_ts, datetime) or ma_ts > sa_ts
            )
            if newer_photo and isinstance(ma_ts, datetime):
                detected_at_dt = ma_ts
            elif isinstance(sa_ts, datetime):
                detected_at_dt = sa_ts
            if (
                newer_photo
                and hasattr(ma_row, "get")
                and isinstance(ma_row.get("asset_id"), str)
            ):
                resolved_url = await _resolve_reachable_image_url(
                    db, tenant_key, f"/media/assets/{ma_row['asset_id'].strip()}"
                )
                if resolved_url:
                    latest_image_url = resolved_url
                    async with httpx.AsyncClient(
                        timeout=30.0, trust_env=False
                    ) as client:
                        source_task_id = await _ensure_external_skin_analysis(
                            client,
                            db=db,
                            task_id=task.task_id,
                            tenant_key=tenant_key,
                            session_key=session_key,
                            source_image_url=resolved_url,
                            image_analysis_task_id="",
                            topic="日常肌肤日记面部状态检测",
                        )
            elif hasattr(sa_row, "get"):
                if isinstance(sa_row.get("image_url"), str) and sa_row.get("image_url"):
                    latest_image_url = str(sa_row["image_url"])
                if (
                    not source_task_id
                    and isinstance(sa_row.get("task_id"), str)
                    and sa_row.get("task_id")
                ):
                    source_task_id = str(sa_row["task_id"])
        except RuntimeError as exc:
            if "NON_FACE_IMAGE" in str(exc):
                logger.warning("executor.skin_diary rejected non-face image: {}", exc)
                return TaskExecutionResult.failed(
                    str(exc),
                    summary="未检测到清晰正脸照，拒绝生成肌肤日记",
                    details={"error_code": "NON_FACE_IMAGE", "retryable": False},
                )
            logger.warning("executor.skin_diary fetch context failed: {}", exc)
        except Exception as exc:
            logger.debug("executor.skin_diary fetch context skipped: {}", exc)

    if diary_generator is None and db is not None and not source_task_id and not latest_image_url:
        return TaskExecutionResult.failed(
            "NEED_FRESH_FACE_PHOTO: 缺少 24 小时内的清晰正脸测肤记录，拒绝生成肌肤日记",
            summary="缺少今日清晰正脸照，无法生成肌肤日记",
            details={"error_code": "NEED_FRESH_FACE_PHOTO", "retryable": False},
        )

    diary_id = f"diary_local_{uuid.uuid5(uuid.NAMESPACE_URL, f'{tenant_key}:{diary_date}:{task.task_id}').hex[:12]}"

    if diary_generator is not None:
        try:
            res = await diary_generator(diary_date=diary_date, user_md=user_md)
        except Exception as exc:
            logger.warning(
                "executor.skin_diary injected diary_generator failed: {}", exc
            )
            return TaskExecutionResult.failed(
                str(exc),
                summary=f"肌肤日记生成失败：{exc}",
                details={
                    "error_code": "SKIN_DIARY_GENERATION_FAILED",
                    "retryable": True,
                },
            )
        morning_steps = [
            {
                "title": s.title if hasattr(s, "title") else str(s.get("title", "")),
                "desc": s.desc if hasattr(s, "desc") else str(s.get("desc", "")),
            }
            for s in (getattr(res, "morningSteps", None) or [])
        ]
        evening_steps = [
            {
                "title": s.title if hasattr(s, "title") else str(s.get("title", "")),
                "desc": s.desc if hasattr(s, "desc") else str(s.get("desc", "")),
            }
            for s in (getattr(res, "eveningSteps", None) or [])
        ]
        chips = [
            {"label": str(c)} if not isinstance(c, dict) else c
            for c in (getattr(res, "chips", None) or [])
        ]
        state_val = str(getattr(res, "state", "stable") or "stable")
        state_label = str(
            getattr(res, "stateLabel", "今日状态稳定！") or "今日状态稳定！"
        )
        summary = str(
            getattr(res, "summary", "") or "今日肌肤状态稳定，请继续温和护肤。"
        )
    else:
        base_url = (
            str(
                getattr(skin_diary_service, "_base_url", None)
                or os.getenv("SKIN_DIARY_SERVICE_BASE_URL")
                or "https://skindiary-test.onrunlab.com"
            )
            .strip()
            .rstrip("/")
        )
        if not base_url:
            err = "SKIN_DIARY_SERVICE_BASE_URL is not configured and MQ submitter is unavailable"
            return TaskExecutionResult.failed(
                err,
                summary=f"外部肌肤日记服务未配置（{err}），不要说今天的日记已经生成。",
                details={
                    "error_code": "EXTERNAL_SERVICE_UNCONFIGURED",
                    "retryable": False,
                },
            )
        try:
            ext_result = await _call_external_skin_diary_http(
                base_url=base_url,
                task_id=task.task_id,
                user_id=tenant_key,
                session_id=session_key,
                source_task_id=source_task_id,
            )
        except Exception as exc:
            logger.warning("executor.skin_diary external HTTP service failed: {}", exc)
            return TaskExecutionResult.failed(
                str(exc),
                summary=f"外部肌肤日记服务调用失败：{exc}",
                details={
                    "error_code": "SKIN_DIARY_GENERATION_FAILED",
                    "retryable": True,
                },
            )
        diary_id = str(ext_result.get("diary_id") or diary_id)
        state_val = str(ext_result.get("state") or "stable")
        state_label = str(ext_result.get("stateLabel") or "今日状态稳定！")
        summary = str(ext_result.get("summary") or "今日完成面部肌肤日记记录。")
        chips = (
            ext_result.get("chips") if isinstance(ext_result.get("chips"), list) else []
        )
        morning_steps = (
            ext_result.get("morning_steps")
            if isinstance(ext_result.get("morning_steps"), list)
            else []
        )
        evening_steps = (
            ext_result.get("evening_steps")
            if isinstance(ext_result.get("evening_steps"), list)
            else []
        )

    morning_steps, evening_steps = await _bind_cabinet_products_to_steps(
        db=db,
        user_id=tenant_key,
        morning_steps=morning_steps,
        evening_steps=evening_steps,
    )
    morning_steps = _ensure_frontend_step_fields(morning_steps)
    evening_steps = _ensure_frontend_step_fields(evening_steps)
    chips = await _enrich_chips_from_recent_findings(
        db=db,
        user_id=tenant_key,
        chips=chips,
    )

    sh_tz = ZoneInfo("Asia/Shanghai")
    if isinstance(detected_at_dt, datetime):
        eff_dt = (
            detected_at_dt.astimezone(sh_tz)
            if detected_at_dt.tzinfo is not None
            else detected_at_dt.replace(tzinfo=sh_tz)
        )
    else:
        eff_dt = datetime.now(sh_tz)
    analyzed_at_str = eff_dt.strftime("%Y-%m-%d %H:%M:%S")

    diary_content = {
        "id": diary_id,
        "contentId": diary_id,
        "diary_id": diary_id,
        "task_id": task.task_id,
        "source_task_id": source_task_id,
        "date": diary_date,
        "analyzedAt": analyzed_at_str,
        "isYesterday": False,
        "title": f"{diary_date} 肌肤日常护肤日志",
        "state": state_val,
        "stateLabel": state_label,
        "summary": summary,
        "chips": chips,
        "morningSteps": morning_steps,
        "eveningSteps": evening_steps,
        "morning_routine": [
            str(s.get("title") or "") for s in morning_steps if isinstance(s, dict)
        ],
        "evening_routine": [
            str(s.get("title") or "") for s in evening_steps if isinstance(s, dict)
        ],
        "skincare_tips": [
            str(c.get("label") or "") for c in chips if isinstance(c, dict)
        ],
        "sourceImageUrls": [latest_image_url] if latest_image_url else [],
        "status": "completed",
    }

    if db is not None and hasattr(db, "acquire") and tenant_key:
        try:
            async with db.acquire() as conn:
                await conn.execute(
                    """
                    INSERT INTO backend.skin_diaries (
                        diary_id, user_id, task_id, session_id, message_id,
                        diary_date, title, summary, morning_routine_json,
                        evening_routine_json, skincare_tips_json, skin_image_url, payload_json
                    ) VALUES (
                        $1, $2::uuid, $3, $4, $5,
                        $6, $7, $8, $9::jsonb,
                        $10::jsonb, $11::jsonb, $12, $13::jsonb
                    )
                    ON CONFLICT (diary_id) DO UPDATE SET
                        summary = EXCLUDED.summary,
                        payload_json = EXCLUDED.payload_json,
                        updated_at = NOW()
                    """,
                    diary_id,
                    tenant_key,
                    task.task_id,
                    str(payload.get("origin_session_key") or session_key),
                    str(payload.get("message_id") or ""),
                    diary_date,
                    diary_content["title"],
                    summary,
                    json.dumps(morning_steps, ensure_ascii=False),
                    json.dumps(evening_steps, ensure_ascii=False),
                    json.dumps(chips, ensure_ascii=False),
                    latest_image_url,
                    json.dumps(diary_content, ensure_ascii=False),
                )
        except Exception as exc:
            logger.warning("executor.skin_diary PG persist failed: {}", exc)
            return TaskExecutionResult.failed(
                "skin_diary_persist_failed",
                summary="肌肤日记写入失败，不要说今天的日记已经生成。",
                details={"error_code": "SKIN_DIARY_PERSIST_FAILED", "retryable": True},
            )

    rag_store = personal_rag_store
    if rag_store is not None:
        try:
            md_text, md_meta = format_skin_diary_markdown(
                diary_id=diary_id,
                user_id=tenant_key,
                diary_date=diary_date,
                diary_payload=diary_content,
                source_task_id=source_task_id,
            )
            await ingest_external_report_to_personal_rag(
                rag_store,
                tenant_key=tenant_key,
                report_kind="skin_diary",
                report_id=diary_id,
                doc_name=f"每日肌肤日记_{diary_date}_{diary_id}.md",
                markdown=md_text,
                metadata=md_meta,
                recorded_at=diary_date,
            )
        except Exception as exc:
            logger.warning(
                "executor.skin_diary auto-ingest to PersonalRagStore failed: {}", exc
            )

    if skin_diary_service is not None and hasattr(
        skin_diary_service, "register_local_diary"
    ):
        skin_diary_service.register_local_diary(diary_id, diary_content)

    output_patch = {
        "skinDiary": {
            "status": "completed",
            "business_ref_id": diary_id,
            "result_summary": summary,
            "diary": diary_content,
        }
    }
    await _update_backend_task(
        db,
        task.task_id,
        status="completed",
        stage="completed",
        progress_percent=100,
        content_id=diary_id,
        result_summary=summary,
    )

    if activation_service is not None:
        try:
            origin_session = str(
                payload.get("origin_session_key")
                or payload.get("session_id")
                or session_key
                or ""
            ).strip()
            req = build_skin_diary_completion_activation(
                tenant_key=tenant_key,
                source_session_key=origin_session,
                task_id=task.task_id,
                result_ref_type="skin_diary_result",
                result_id=diary_id,
                result_summary=summary,
            )
            if req is not None:
                await activation_service.enqueue(req)
        except Exception as exc:
            logger.warning("executor.skin_diary enqueue activation failed: {}", exc)

    logger.info(
        "executor.skin_diary external generation completed: tenant={} task_id={} diary_id={}",
        tenant_key,
        task.task_id,
        diary_id,
    )
    return TaskExecutionResult.succeeded(
        summary=summary,
        details={
            "diary_id": diary_id,
            "external_job_id": diary_id,
            "business_ref_type": "skin_diary_result",
            "business_ref_id": diary_id,
            "output_json": output_patch,
            "status": "succeeded",
        },
    )


async def _call_external_skin_diary_http(
    *,
    base_url: str,
    task_id: str,
    user_id: str,
    session_id: str,
    source_task_id: str,
) -> dict[str, Any]:
    """请求外部 ''SKIN_DIARY_SERVICE_BASE_URL'' 接口触发并获取真实生成的肌肤日记内容。"""
    async with httpx.AsyncClient(timeout=30.0, trust_env=False) as client:
        gen_resp = await client.post(
            f"{base_url}/v2/diaries/generate",
            json={
                "task_id": task_id,
                "confirmation_id": task_id,
                "user_id": user_id,
                "session_id": session_id,
                "source_task_id": source_task_id,
            },
        )
        if gen_resp.status_code not in (200, 201, 202):
            raise RuntimeError(
                f"SkinDiary POST /v2/diaries/generate failed: status={gen_resp.status_code} body={gen_resp.text[:300]}"
            )
        for _ in range(8):
            sc_resp = await client.get(
                f"{base_url}/service-contents/by-request",
                params={
                    "user_id": user_id,
                    "task_id": task_id,
                    "session_id": session_id,
                    "message_id": task_id,
                },
            )
            if sc_resp.status_code == 200:
                sc_json = sc_resp.json()
                items = sc_json.get("service_contents") or []
                if items:
                    row = items[0]
                    content = row.get("content") or {}
                    res_obj = ((row.get("data") or {}).get("content_json") or {}).get(
                        "result"
                    ) or {}
                    m_steps = [
                        _normalize_ext_step(s)
                        for s in (res_obj.get("morning_steps") or [])
                        if isinstance(s, dict)
                    ]
                    e_steps = [
                        _normalize_ext_step(s)
                        for s in (res_obj.get("evening_steps") or [])
                        if isinstance(s, dict)
                    ]
                    chips = [
                        _normalize_ext_chip(c)
                        for c in (res_obj.get("chips") or [])
                        if isinstance(c, dict) and c.get("label")
                    ]
                    return {
                        "diary_id": str(
                            (row.get("identity") or {}).get("id") or task_id
                        ),
                        "state": str(res_obj.get("state") or "stable"),
                        "stateLabel": "今日状态稳定！",
                        "summary": str(
                            content.get("summary")
                            or res_obj.get("summary")
                            or "今日肌肤日记已生成"
                        ),
                        "chips": chips,
                        "morning_steps": m_steps,
                        "evening_steps": e_steps,
                    }
            await asyncio.sleep(3.0)

        adv_resp = await client.get(
            f"{base_url}/v2/life-advice/current", params={"user_id": user_id}
        )
        if adv_resp.status_code == 200:
            adv_data = ((adv_resp.json().get("data") or {}).get("current") or {}).get(
                "advice_json"
            ) or []
            if adv_data:
                chips = [
                    {
                        "label": str(a.get("title") or "生活建议").strip(),
                        **(
                            {"analysis": str(a.get("analysis") or "").strip()}
                            if str(a.get("analysis") or "").strip()
                            else {}
                        ),
                        **(
                            {
                                "suggestion": str(
                                    a.get("body") or a.get("suggestion") or ""
                                ).strip()
                            }
                            if str(a.get("body") or a.get("suggestion") or "").strip()
                            else {}
                        ),
                    }
                    for a in adv_data
                    if isinstance(a, dict)
                ]
                e_steps = [
                    {
                        "title": str(a.get("title") or "护肤建议").strip(),
                        "desc": str(a.get("body") or "").strip(),
                        "usage": str(a.get("body") or "").strip(),
                        "effect": "日常温和修护与维稳",
                    }
                    for a in adv_data[:3]
                    if isinstance(a, dict)
                ]
                return {
                    "diary_id": f"diary_{task_id}",
                    "state": "stable",
                    "stateLabel": "今日肌肤养护方案已更新",
                    "summary": str(
                        adv_data[0].get("body") or "已同步最新面部检测生活与护肤建议"
                    ),
                    "chips": chips,
                    "morning_steps": e_steps[:2],
                    "evening_steps": e_steps,
                }
        raise RuntimeError(
            f"SkinDiary service did not return content within timeout for task_id={task_id}"
        )


def _normalize_ext_chip(chip: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {"label": str(chip.get("label") or "").strip()}
    if "isNew" in chip:
        out["isNew"] = bool(chip.get("isNew"))
    if chip.get("severity"):
        out["severity"] = str(chip["severity"]).strip()
    if chip.get("analysis"):
        out["analysis"] = str(chip["analysis"]).strip()
    suggestion = str(
        chip.get("suggestion") or chip.get("desc") or chip.get("description") or ""
    ).strip()
    if suggestion:
        out["suggestion"] = suggestion
    care = chip.get("care_suggestions")
    if isinstance(care, list):
        cleaned = [str(x).strip() for x in care if str(x).strip()]
        if cleaned:
            out["care_suggestions"] = cleaned
    urls = chip.get("image_urls") or chip.get("imageUrls")
    if isinstance(urls, list):
        cleaned_urls = [str(u).strip() for u in urls if str(u).strip()]
        if cleaned_urls:
            out["image_urls"] = cleaned_urls
    return out


def _ensure_frontend_step_fields(steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    for idx, raw in enumerate(steps or [], start=1):
        if not isinstance(raw, dict):
            continue
        title = str(raw.get("title") or "").strip()
        if not title:
            continue
        usage = str(
            raw.get("usage")
            or raw.get("desc")
            or raw.get("effect")
            or f"按步骤使用{title}"
        ).strip()
        effect = str(
            raw.get("effect")
            or raw.get("selectionReason")
            or raw.get("desc")
            or "温和清洁修护与维稳"
        ).strip()
        order_val = raw.get("order")
        try:
            order = int(order_val) if order_val is not None else idx
        except (TypeError, ValueError):
            order = idx
        step = dict(raw)
        step["order"] = order
        step["title"] = title
        step["usage"] = usage
        step["effect"] = effect
        if not step.get("desc"):
            step["desc"] = usage
        normalized.append(step)
    return normalized


async def _enrich_chips_from_recent_findings(
    *,
    db: Any,
    user_id: str,
    chips: list[Any],
) -> list[Any]:
    """当传入 chips 仅有纯标题而缺乏问题解析、护理建议或局部切片图时，从近期深度报告/检测信号补齐。"""
    normalized_chips = [
        dict(c)
        for c in (chips or [])
        if isinstance(c, dict) and str(c.get("label") or "").strip()
    ]
    has_rich = any(
        bool(str(c.get("analysis") or "").strip()) and bool(c.get("image_urls"))
        for c in normalized_chips
    )
    if has_rich or db is None or not hasattr(db, "acquire") or not is_uuid(user_id):
        return normalized_chips or list(chips or [])

    signals: list[dict[str, Any]] = []
    try:
        async with db.acquire() as conn:
            dr_row = await conn.fetchrow(
                """
                SELECT payload_json->'decode_json'->'signals' AS signals
                FROM backend.deep_reports
                WHERE user_id = $1::uuid AND deleted = FALSE
                ORDER BY created_at DESC LIMIT 1
                """,
                user_id,
            )
            raw_sigs = dr_row.get("signals") if hasattr(dr_row, "get") else None
            if isinstance(raw_sigs, str):
                raw_sigs = json.loads(raw_sigs)
            if isinstance(raw_sigs, list):
                signals = [s for s in raw_sigs if isinstance(s, dict)]

            if not signals:
                sa_row = await conn.fetchrow(
                    """
                    SELECT payload_json
                    FROM backend.skin_analyses
                    WHERE user_id = $1::uuid AND deleted = FALSE
                    ORDER BY created_at DESC LIMIT 1
                    """,
                    user_id,
                )
                sa_payload = (
                    sa_row.get("payload_json") if hasattr(sa_row, "get") else None
                )
                if isinstance(sa_payload, str):
                    sa_payload = json.loads(sa_payload)
                if isinstance(sa_payload, dict):
                    sc_list = (sa_payload.get("external_service_content") or {}).get(
                        "service_contents"
                    ) or []
                    for sc in sc_list:
                        if not isinstance(sc, dict):
                            continue
                        cj = sc.get("content_json")
                        if isinstance(cj, list) and cj and isinstance(cj[0], dict):
                            dec = cj[0].get("decode_json")
                            if isinstance(dec, str):
                                dec = json.loads(dec)
                            if isinstance(dec, dict) and isinstance(
                                dec.get("signals"), list
                            ):
                                signals = [
                                    s for s in dec["signals"] if isinstance(s, dict)
                                ]
                                break
    except Exception as exc:
        logger.debug("executor.skin_diary enrich chips skipped: {}", exc)
        return normalized_chips or list(chips or [])

    if not signals:
        return normalized_chips or list(chips or [])

    enriched: list[dict[str, Any]] = []
    used_crops: set[str] = set()
    for sig in signals[:6]:
        label = str(
            sig.get("name") or sig.get("label") or sig.get("signalCode") or ""
        ).strip()
        if not label:
            continue
        analysis = str(sig.get("aiAnalysis") or sig.get("aiLevelDetail") or "").strip()
        western_detail = str(sig.get("westernMedicineDetail") or "").strip()
        if analysis and western_detail:
            first_sent = western_detail.split("。")[0].strip()
            if first_sent and first_sent not in analysis:
                analysis = f"{analysis} {first_sent}。"
        western_steps = (
            ((sig.get("formula") or {}).get("western") or [])
            if isinstance(sig.get("formula"), dict)
            else []
        )
        care_parts: list[str] = []
        for w in western_steps[:2]:
            if isinstance(w, dict):
                w_name = str(w.get("name") or "").strip()
                w_step = str(w.get("step") or "").strip()
                if w_name and w_step:
                    care_parts.append(f"{w_name}：{w_step}")
                elif w_name or w_step:
                    care_parts.append(w_name or w_step)
        suggestion = (
            "；".join(care_parts) or str(sig.get("aiLevelDetail") or "").strip()
        )

        crop_urls: list[str] = []
        for im in sig.get("images") or []:
            if not isinstance(im, dict):
                continue
            url = str(im.get("url") or "").strip()
            img_label = str(im.get("label") or "").strip()
            if url and img_label != "原图" and url.split("?")[0] not in used_crops:
                crop_urls.append(url)
        if crop_urls:
            used_crops.add(crop_urls[0].split("?")[0])

        chip_item: dict[str, Any] = {"label": label}
        if analysis:
            chip_item["analysis"] = analysis
        if suggestion:
            chip_item["suggestion"] = suggestion
        if crop_urls:
            chip_item["image_urls"] = crop_urls
        enriched.append(chip_item)

    return enriched if enriched else (normalized_chips or list(chips or []))


def _normalize_ext_step(step: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {
        "title": str(step.get("title") or step.get("stepTitle") or ""),
        "desc": str(
            step.get("usage")
            or step.get("usage_summary")
            or step.get("desc")
            or step.get("effect")
            or ""
        ),
    }
    pid = str(
        step.get("cabinet_product_id") or step.get("cabinetProductId") or ""
    ).strip()
    if pid:
        out["cabinet_product_id"] = pid
        out["cabinetProductId"] = pid
    for extra in (
        "effect",
        "focusArea",
        "focus_area",
        "usage",
        "selectionReason",
        "selection_reason",
    ):
        val = step.get(extra)
        if val:
            out[extra] = str(val)
    return out


def _classify_skincare_role(text: str, category: str = "") -> str:
    combined = f"{category} {text}"
    lower = combined.lower()
    if any(k in combined for k in ("洁面", "洗面", "洁颜", "卸妆", "洁肤")):
        return "cleanser"
    if any(k in combined for k in ("防晒", "隔离")) or "spf" in lower:
        return "sunscreen"
    if any(
        k in combined
        for k in ("爽肤", "柔肤", "化妆水", "保湿水", "精华水", "喷雾", "调理水")
    ):
        return "toner"
    if (
        any(
            k in combined
            for k in ("精华", "原液", "安瓶", "壬二酸", "水杨酸", "烟酰胺", "视黄醇")
        )
        or "b5" in lower
    ):
        return "essence"
    if any(
        k in combined for k in ("面霜", "乳液", "修护霜", "保湿霜", "凝露", "修护乳")
    ):
        return "moisturizer"
    return "care"


def _step_from_cabinet_product(
    prod: dict[str, Any], *, time_of_day: str
) -> dict[str, Any]:
    role = prod["role"]
    default_titles = {
        "cleanser": "温和洁面",
        "toner": "补水打底",
        "essence": "功效修护",
        "moisturizer": "保湿锁水",
        "sunscreen": "日间防晒",
        "care": f"{time_of_day}基础护理",
    }
    title = default_titles.get(role, f"{time_of_day}护理")
    spec = f"（{prod['spec']}）" if prod["spec"] else ""
    usage_hint = (
        "白天取适量均匀涂抹面部与颈部。"
        if role == "sunscreen"
        else "取适量轻柔涂抹于面部并轻拍吸收。"
    )
    desc = f"使用【{prod['display']}{spec}】进行{title}。{usage_hint}"
    return {
        "title": f"{title} · {prod['display']}",
        "desc": desc,
        "usage": desc,
        "effect": "、".join(prod["tags"][:3]) if prod["tags"] else prod["category"],
        "cabinet_product_id": prod["product_id"],
        "cabinetProductId": prod["product_id"],
        "selectionReason": f"已关联护肤柜在用单品：{prod['display']}",
    }


async def _bind_cabinet_products_to_steps(
    *,
    db: Any,
    user_id: str,
    morning_steps: list[dict[str, Any]],
    evening_steps: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """将用户 ''backend.skincare_cabinet_products'' 中的活跃产品精准绑定到肌肤日记早晚护肤步骤。"""
    m_steps = [dict(s) for s in (morning_steps or []) if isinstance(s, dict)]
    e_steps = [dict(s) for s in (evening_steps or []) if isinstance(s, dict)]

    def _has_bound(steps: list[dict[str, Any]]) -> bool:
        return any(
            str(s.get("cabinet_product_id") or s.get("cabinetProductId") or "").strip()
            for s in steps
        )

    if _has_bound(m_steps) and _has_bound(e_steps):
        return m_steps, e_steps
    if db is None or not hasattr(db, "acquire") or not is_uuid(user_id):
        return m_steps, e_steps

    try:
        async with db.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT product_id, brand, product_name, spec, category, efficacy_tags_json
                FROM backend.skincare_cabinet_products
                WHERE user_id = $1::uuid
                  AND usage_status = 'using'
                  AND in_cabinet = TRUE
                  AND deleted = FALSE
                ORDER BY updated_at DESC
                LIMIT 12
                """,
                user_id,
            )
    except Exception as exc:
        logger.debug("executor.skin_diary cabinet query skipped: {}", exc)
        return m_steps, e_steps

    if not isinstance(rows, (list, tuple)):
        return m_steps, e_steps

    products: list[dict[str, Any]] = []
    for row in rows:
        if not hasattr(row, "get"):
            continue
        pid = row.get("product_id")
        if not isinstance(pid, str) or not pid.strip():
            continue
        brand = str(row.get("brand") or "").strip()
        name = str(row.get("product_name") or "").strip()
        if not name and not brand:
            continue
        display = name if (not brand or name.startswith(brand)) else f"{brand} {name}"
        category = str(row.get("category") or "").strip()
        tags = [
            str(t).strip()
            for t in parse_json_list(row.get("efficacy_tags_json"))
            if str(t).strip()
        ]
        role = _classify_skincare_role(f"{display} {' '.join(tags)}", category)
        products.append(
            {
                "product_id": pid.strip(),
                "display": display,
                "spec": str(row.get("spec") or "").strip(),
                "category": category or "护肤品",
                "tags": tags,
                "role": role,
            }
        )

    if not products:
        return m_steps, e_steps

    role_order = {
        "cleanser": 0,
        "toner": 1,
        "essence": 2,
        "moisturizer": 3,
        "care": 4,
        "sunscreen": 5,
    }
    morning_pool = sorted(products, key=lambda p: role_order.get(p["role"], 4))
    evening_pool = sorted(
        [p for p in products if p["role"] != "sunscreen"],
        key=lambda p: role_order.get(p["role"], 4),
    )
    if not evening_pool:
        evening_pool = morning_pool

    def _enrich(
        steps: list[dict[str, Any]],
        pool: list[dict[str, Any]],
        *,
        time_of_day: str,
        allow_sunscreen: bool,
    ) -> list[dict[str, Any]]:
        if _has_bound(steps):
            return steps
        used: set[str] = set()
        bound_count = 0
        for step in steps:
            step_role = _classify_skincare_role(
                f"{step.get('title', '')} {step.get('desc', '')} {step.get('usage', '')}"
            )
            if not allow_sunscreen and step_role == "sunscreen":
                continue
            chosen = next(
                (
                    p
                    for p in pool
                    if p["product_id"] not in used and p["role"] == step_role
                ),
                None,
            )
            if chosen is not None:
                used.add(chosen["product_id"])
                step["cabinet_product_id"] = chosen["product_id"]
                step["cabinetProductId"] = chosen["product_id"]
                step.setdefault(
                    "selectionReason", f"关联护肤柜在用单品：{chosen['display']}"
                )
                bound_count += 1
        if bound_count == 0:
            generated = [
                _step_from_cabinet_product(p, time_of_day=time_of_day)
                for p in pool[:4]
                if p["product_id"] not in used
            ]
            return generated + steps[: max(0, 4 - len(generated))]
        return steps

    return (
        _enrich(m_steps, morning_pool, time_of_day="晨间", allow_sunscreen=True),
        _enrich(e_steps, evening_pool, time_of_day="晚间", allow_sunscreen=False),
    )
