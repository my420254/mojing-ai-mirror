"""对接真实外部 DeepResearch 服务(支持 Kafka MQ 与 HTTP 直连)的深度护肤报告任务执行器。"""

from __future__ import annotations

import asyncio
import json
import os
import re
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
from loguru import logger

from Mojing.delivery.cards import result_card, task_card
from Mojing.rag.external_report_ingestor import (
    format_deep_report_markdown,
    ingest_external_report_to_personal_rag,
)
from Mojing.rag.personal_rag_store import PersonalRagStore
from Mojing.runtime.activations import build_deep_report_completion_activation
from Mojing.runtime.task_protocol import TaskEnvelope, TaskExecutionResult

_POLL_INTERVAL_SECONDS = 5.0
_MAX_POLL_ATTEMPTS = 150
_LOCAL_ASSET_RE = re.compile(r"/media/assets/([0-9a-fA-F-]{36})")

_STAGE_PROGRESS_MAP: dict[str, tuple[str, int]] = {
    "created": ("task_created", 5),
    "queued": ("task_created", 8),
    "accepted": ("task_created", 10),
    "running": ("profile_merge", 25),
    "image_analysis": ("image_analysis", 20),
    "profile_merge": ("profile_merge", 35),
    "analyzing": ("deep_content", 50),
    "researching": ("deep_content", 60),
    "deep_content": ("deep_content", 65),
    "care_plan": ("care_plan", 80),
    "formatting": ("formatting", 92),
    "completed": ("formatting", 100),
}


def _map_external_progress(
    ext_status: str, ext_stage: str | None, ext_progress: Any
) -> tuple[str, int]:
    """将外部 DeepResearch 服务的执行阶段与子进度映射约束至小程序展示进度区间。"""
    stage_key = str(ext_stage or ext_status or "").strip().lower()
    mapped_stage, default_pct = _STAGE_PROGRESS_MAP.get(stage_key, ("deep_content", 45))
    try:
        raw_pct = int(ext_progress) if ext_progress is not None else default_pct
    except (TypeError, ValueError):
        raw_pct = default_pct
    pct = max(5, min(95 if ext_status != "completed" else 100, raw_pct or default_pct))
    return mapped_stage, pct


async def _build_terminal_card_json(
    *,
    task_id: str,
    status: str,
    content_id: str | None,
    failure_message: str | None,
) -> str | None:
    clean_status = str(status or "").strip().lower()
    if clean_status == "completed" and content_id:
        card_obj = result_card(
            card_id=f"task:{task_id}",
            source_kind="deep_report",
            title="深度报告",
            body="深度报告已生成，可查看完整内容。",
            task_id=task_id,
            result_id=content_id,
            content_id=content_id,
            variant="result_collapsed",
        )
        return json.dumps(card_obj, ensure_ascii=False)
    if clean_status == "failed":
        fail_body = (
            str(failure_message or "").strip() or "深度报告生成失败，可点击重试。"
        )[:180]
        card_obj = task_card(
            card_id=f"task:{task_id}",
            source_kind="deep_report",
            title="深度报告",
            body=fail_body,
            task_id=task_id,
            status="failed",
            progress_percent=0,
            retryable=True,
        )
        return json.dumps(card_obj, ensure_ascii=False)
    return None


async def _update_backend_task(
    db: Any,
    task_id: str,
    *,
    status: str,
    stage: str | None = None,
    progress_percent: int | None = None,
    content_id: str | None = None,
    failure_code: str | None = None,
    failure_message: str | None = None,
    result_summary: str | None = None,
) -> None:
    """Single-Writer 边界收口：Python Executor 严禁直写 backend.backend_tasks / backend.chat_messages，仅维护自身 agent_runtime_tasks 心跳，并通过 Go 后端 /internal/agent/tasks/{task_id}/progress 投影进度与终态产物。"""
    if db is not None and hasattr(db, "acquire") and task_id:
        try:
            async with db.acquire() as conn:
                await conn.execute(
                    """
                    UPDATE agent.agent_runtime_tasks
                    SET updated_at = NOW()
                    WHERE task_id = $1 AND deleted = FALSE
                    """,
                    task_id,
                )
        except Exception as exc:
            logger.debug("executor.deep_research agent_runtime_tasks touch skipped: {}", exc)

    backend_base = (
        str(
            os.getenv("BACKEND_API_BASE_URL")
            or os.getenv("BACKEND_SERVICE_BASE_URL")
            or os.getenv("MOJING_BACKEND_BASE_URL")
            or ""
        )
        .strip()
        .rstrip("/")
    )
    if backend_base and task_id and (status or stage or progress_percent is not None or content_id or failure_message):
        try:
            from Mojing.config import make_backend_agent_projection_token

            token = make_backend_agent_projection_token()
            headers = {"Authorization": f"Bearer {token}"} if token else {}
            body: dict[str, Any] = {
                "status": str(status or "progress"),
                "stage": str(stage or ""),
                "progress_percent": int(progress_percent or 0),
            }
            if content_id:
                body["content_id"] = str(content_id).strip()
            if result_summary:
                body["result_summary"] = str(result_summary).strip()
            if failure_code:
                body["failure_code"] = str(failure_code).strip()
            if failure_message:
                body["failure_message"] = str(failure_message).strip()
            async with httpx.AsyncClient(timeout=5.0, trust_env=False) as client:
                resp = await client.post(
                    f"{backend_base}/internal/agent/tasks/{task_id}/progress",
                    json=body,
                    headers=headers,
                )
                if hasattr(resp, "raise_for_status"):
                    resp.raise_for_status()
        except Exception as exc:
            logger.warning(
                "executor.deep_research progress projection failed: task_id={} err={}",
                task_id,
                exc,
            )


def _is_expired_presigned_url(url: str) -> bool:
    """判断火山引擎对象存储(TOS)预签名 URL 是否已过期或距离过期不足 60 秒。"""
    raw = str(url or "").strip()
    if not raw.startswith("http") or "X-Tos-Date=" not in raw:
        return False
    try:
        qs = parse_qs(urlparse(raw).query)
        date_str = (qs.get("X-Tos-Date") or [""])[0]
        expires_str = (qs.get("X-Tos-Expires") or ["0"])[0]
        if not date_str or not expires_str:
            return False
        signed_at = datetime.strptime(date_str, "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)
        expires_s = int(expires_str)
        return datetime.now(UTC) >= signed_at + timedelta(
            seconds=max(0, expires_s - 60)
        )
    except (ValueError, TypeError):
        return False


async def _is_task_cancelled(db: Any, task_id: str) -> bool:
    """检查当前深度报告任务是否已被用户或后台接口标记为取消。"""
    if db is None or (not hasattr(db, "acquire_readonly") and not hasattr(db, "acquire")) or not task_id:
        return False
    acq = db.acquire_readonly if hasattr(db, "acquire_readonly") else db.acquire
    try:
        async with acq() as conn:
            bt_row = await conn.fetchrow(
                "SELECT status FROM backend.backend_tasks WHERE task_id = $1 AND deleted = FALSE LIMIT 1",
                task_id,
            )
            rt_row = await conn.fetchrow(
                "SELECT status FROM agent.agent_runtime_tasks WHERE task_id = $1 AND deleted = FALSE LIMIT 1",
                task_id,
            )
        for row in (bt_row, rt_row):
            if hasattr(row, "get"):
                st = row.get("status")
                if isinstance(st, str) and st.strip().lower() == "cancelled":
                    return True
    except Exception as exc:
        logger.debug("executor.deep_research cancellation check skipped: {}", exc)
    return False


async def _refresh_via_backend(
    *,
    raw_url: str = "",
    asset_id: str | None = None,
    object_key: str | None = None,
    user_id: str | None = None,
) -> str:
    from Mojing.services.image_download import ImageDownloadError, fresh_download_url

    try:
        return await fresh_download_url(
            raw_url,
            asset_id=asset_id,
            object_key=object_key,
            user_id=user_id,
        )
    except ImageDownloadError as exc:
        logger.debug("executor.deep_research backend media refresh skipped: {}", exc)
        return ""


async def _resolve_reachable_image_url(db: Any, tenant_key: str, raw_url: str) -> str:
    """通过 Go Backend 单点签名接口将本地 '/media/assets/{uuid}'、过期签名 URL 或对象键刷新为可达 HTTPS 直链。"""
    url = str(raw_url or "").strip()
    if (
        url.startswith("https://")
        and "127.0.0.1" not in url
        and "localhost" not in url
        and not _is_expired_presigned_url(url)
    ):
        return url

    match = _LOCAL_ASSET_RE.search(url)
    matched_asset_id = match.group(1) if match else None
    if url:
        signed_direct = await _refresh_via_backend(
            raw_url=url,
            asset_id=matched_asset_id,
            user_id=tenant_key or None,
        )
        if signed_direct:
            return signed_direct

    if db is not None and hasattr(db, "acquire_readonly"):
        if matched_asset_id:
            try:
                async with db.acquire_readonly(tenant_key=tenant_key or None) as conn:
                    row = await conn.fetchrow(
                        "SELECT object_key, media_url FROM backend.media_assets WHERE id = $1::uuid AND deleted = FALSE",
                        matched_asset_id,
                    )
                if hasattr(row, "get"):
                    obj_key = row.get("object_key")
                    if isinstance(obj_key, str) and obj_key.strip():
                        signed = await _refresh_via_backend(
                            asset_id=matched_asset_id,
                            object_key=obj_key,
                            user_id=tenant_key or None,
                        )
                        if signed:
                            return signed
                    stored_url = row.get("media_url")
                    if (
                        isinstance(stored_url, str)
                        and stored_url.startswith("https://")
                        and not _is_expired_presigned_url(stored_url)
                    ):
                        return stored_url.strip()
            except Exception as exc:
                logger.debug(
                    "executor.deep_research media_assets lookup failed: {}", exc
                )

        if tenant_key:
            try:
                async with db.acquire_readonly(tenant_key=tenant_key) as conn:
                    ma_row = await conn.fetchrow(
                        """
                        SELECT id::text AS asset_id, object_key, media_url FROM backend.media_assets
                        WHERE user_id::text = $1 AND media_type = 'image' AND deleted = FALSE
                        ORDER BY created_at DESC LIMIT 1
                        """,
                        tenant_key,
                    )
                    if hasattr(ma_row, "get"):
                        obj_key = ma_row.get("object_key")
                        if isinstance(obj_key, str) and obj_key.strip():
                            signed = await _refresh_via_backend(
                                asset_id=str(ma_row.get("asset_id") or "") or None,
                                object_key=obj_key,
                                user_id=tenant_key,
                            )
                            if signed:
                                return signed
                        stored_url = ma_row.get("media_url")
                        if (
                            isinstance(stored_url, str)
                            and stored_url.startswith("https://")
                            and not _is_expired_presigned_url(stored_url)
                        ):
                            return stored_url.strip()
                    sa_row = await conn.fetchrow(
                        """
                        SELECT image_url FROM backend.skin_analyses
                        WHERE user_id::text = $1 AND deleted = FALSE AND image_url LIKE 'https://%'
                        ORDER BY created_at DESC LIMIT 1
                        """,
                        tenant_key,
                    )
                    if hasattr(sa_row, "get"):
                        sa_img = sa_row.get("image_url")
                        if isinstance(sa_img, str) and sa_img.strip():
                            if not _is_expired_presigned_url(sa_img):
                                return sa_img.strip()
                            refreshed_sa = await _refresh_via_backend(
                                raw_url=sa_img.strip(), user_id=tenant_key
                            )
                            if refreshed_sa:
                                return refreshed_sa
            except Exception as exc:
                logger.debug(
                    "executor.deep_research latest HTTPS image lookup failed: {}", exc
                )
    return url


async def _ensure_external_skin_analysis(
    client: httpx.AsyncClient,
    *,
    db: Any,
    task_id: str,
    tenant_key: str,
    session_key: str,
    source_image_url: str,
    image_analysis_task_id: str,
    topic: str,
    trace_id: str = "",
) -> str:
    """校验前置 ''image_analysis_task_id'' 在外部 SkinProcessor 是否就绪；必要时先行触发一次测肤分析。"""
    sp_base = (
        str(
            os.getenv("SKIN_PROCESSOR_SERVICE_BASE_URL")
            or "https://skinprocessor-test.onrunlab.com"
        )
        .strip()
        .rstrip("/")
    )

    if image_analysis_task_id and sp_base:
        try:
            chk = await client.get(
                f"{sp_base}/skin-analysis/service-contents/by-task/{image_analysis_task_id}",
                params={"user_id": tenant_key},
            )
            if chk.status_code == 200:
                return image_analysis_task_id
        except Exception as exc:
            logger.debug(
                "SkinProcessor check failed for {}: {}", image_analysis_task_id, exc
            )

    if not sp_base or not source_image_url.startswith("http"):
        return image_analysis_task_id

    live_sa_task_id = f"sa-live-{task_id[:12]}"
    await _update_backend_task(
        db, task_id, status="progress", stage="image_analysis", progress_percent=15
    )
    from Mojing.api.request_link import resolve_active_trace_id

    sp_req = {
        "task_id": live_sa_task_id,
        "message_id": live_sa_task_id,
        "user_id": tenant_key,
        "session_id": session_key or f"main:{tenant_key}",
        "image": source_image_url,
        "query": topic or "面部皮肤分析",
        "trace_id": resolve_active_trace_id(trace_id),
    }
    sp_resp = await client.post(
        f"{sp_base}/skin-analysis/tasks", json=sp_req, timeout=60.0
    )
    if sp_resp.status_code not in (200, 201, 202):
        raise RuntimeError(
            f"SkinProcessor POST /skin-analysis/tasks failed: status={sp_resp.status_code} body={sp_resp.text[:300]}"
        )
    sc_data: dict[str, Any] = {}
    try:
        sc_resp = await client.get(
            f"{sp_base}/skin-analysis/service-contents/by-task/{live_sa_task_id}",
            params={"user_id": tenant_key},
        )
        if sc_resp.status_code == 200:
            sc_data = sc_resp.json()
    except Exception as exc:
        logger.debug("SkinProcessor service-contents fetch skipped: {}", exc)

    if db is not None and hasattr(db, "acquire") and tenant_key:
        sc_obj = (
            sc_data.get("service_content")
            if isinstance(sc_data.get("service_content"), dict)
            else sc_data
        )
        raw_sc_text = json.dumps(sc_obj or {}, ensure_ascii=False)
        if "未检测到面部" in raw_sc_text or "非面部自拍" in raw_sc_text:
            raise RuntimeError(
                "NON_FACE_IMAGE: SkinProcessor 未检测到清晰正脸（疑似商品/非自拍图片），已拒绝写入肤质分析与肌肤日记。"
            )
        try:
            content_meta = (
                sc_obj.get("content")
                if isinstance(sc_obj, dict) and isinstance(sc_obj.get("content"), dict)
                else {}
            )
            summary = str(
                content_meta.get("summary") or "面部皮肤光学检测已完成"
            ).strip()
            parsed_scores: list[float] = []
            parsed_skin_type = ""
            for ref in (sc_obj.get("formatted_object_refs") or []) if isinstance(sc_obj, dict) else []:
                if isinstance(ref, dict) and ref.get("type") == "normalized_report":
                    t1 = (ref.get("value") or {}).get("tab1_radar") or {}
                    for dim in t1.get("radarDimensions") or []:
                        if isinstance(dim, dict) and isinstance(dim.get("score"), (int, float)):
                            parsed_scores.append(float(dim["score"]))
                    oil_name = (((t1.get("skinAttribute") or {}).get("oilType") or {}).get("name") or "").strip()
                    if oil_name:
                        parsed_skin_type = oil_name
            overall_score = int(round(sum(parsed_scores) / len(parsed_scores))) if parsed_scores else None
            sa_payload = {
                "analysis_id": live_sa_task_id,
                "task_id": live_sa_task_id,
                "user_id": tenant_key,
                "image_url": source_image_url,
                "summary": summary,
                "external_service_content": sc_obj or {},
            }
            async with db.acquire() as conn:
                await conn.execute(
                    """
                    INSERT INTO backend.skin_analyses (
                        analysis_id, user_id, task_id, session_id, message_id,
                        overall_score, skin_type, summary, issues_json, radar_dimensions_json,
                        image_url, is_partial_face, payload_json
                    ) VALUES (
                        $1, $2::uuid, $3, $4, $5,
                        COALESCE($6, 0), $7, $8, '[]'::jsonb, '[]'::jsonb,
                        $9, FALSE, $10::jsonb
                    )
                    ON CONFLICT (analysis_id) DO UPDATE SET
                        overall_score = EXCLUDED.overall_score,
                        skin_type = EXCLUDED.skin_type,
                        summary = EXCLUDED.summary,
                        payload_json = EXCLUDED.payload_json,
                        updated_at = NOW()
                    """,
                    live_sa_task_id,
                    tenant_key,
                    live_sa_task_id,
                    session_key or f"main:{tenant_key}",
                    live_sa_task_id,
                    overall_score,
                    parsed_skin_type or "待确认",
                    summary,
                    source_image_url,
                    json.dumps(sa_payload, ensure_ascii=False),
                )
                await conn.execute(
                    """
                    UPDATE agent.agent_media_assets
                    SET latest_analysis_status = 'succeeded',
                        completed_at = COALESCE(completed_at, NOW()),
                        updated_at = NOW()
                    WHERE media_id = (
                        SELECT media_id FROM agent.agent_media_assets
                        WHERE user_id = $1 AND media_type = 'image' AND deleted = FALSE
                        ORDER BY created_at DESC LIMIT 1
                    )
                    """,
                    tenant_key,
                )
        except Exception as exc:
            logger.warning(
                "executor.deep_research persist live skin_analysis skipped: {}", exc
            )

    return live_sa_task_id


def _clean_deep_report_summary(
    raw_summary: str,
    *,
    overview_json: dict[str, Any] | None = None,
    signal_names: list[Any] | None = None,
) -> str:
    raw = str(raw_summary or "").strip()
    if raw and "#" not in raw and "|" not in raw and "[^" not in raw:
        return raw
    intro = str((overview_json or {}).get("introText") or "").strip()
    sigs = [
        str(s).strip()
        for s in (signal_names or [])
        if str(s).strip() and str(s).strip() not in {"大美女", "大帅哥"}
    ][:3]
    if intro:
        return f"{intro} 重点关注：{'、'.join(sigs)}" if sigs else intro
    cleaned = re.sub(r"\[\^\d+\]", "", raw)
    cleaned = re.sub(r"\|\s*信号名称\s*\|\s*分布区域\s*\|\s*核心机制\s*\|", " ", cleaned)
    cleaned = re.sub(r"\|[-:\s|]+\|", " ", cleaned)
    cleaned = re.sub(r"#{1,6}\s*", "", cleaned)
    cleaned = cleaned.replace("|", " ").replace("**", "").replace("`", "")
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if not cleaned:
        return "已完成五维肤质评估、成因解析与分阶护理方案。"
    return f"{cleaned[:80]}…" if len(cleaned) > 80 else cleaned


async def _persist_completed_deep_report(
    db: Any,
    *,
    report_id: str,
    task_id: str,
    tenant_key: str,
    detail_data: dict[str, Any],
    fallback_image_url: str,
) -> None:
    """将外部 DeepResearch 返回的已生成深度报告持久化写入 ''backend.deep_reports'' 表。"""
    if db is None or not hasattr(db, "acquire") or not tenant_key:
        return
    ov = (
        detail_data.get("overview_json")
        if isinstance(detail_data.get("overview_json"), dict)
        else {}
    )
    dec = (
        detail_data.get("decode_json")
        if isinstance(detail_data.get("decode_json"), dict)
        else {}
    )
    radar = (
        ov.get("radarDimensions") if isinstance(ov.get("radarDimensions"), list) else []
    )
    signals = dec.get("signals") if isinstance(dec.get("signals"), list) else []
    sig_names = (
        detail_data.get("signal_names")
        if isinstance(detail_data.get("signal_names"), list)
        else []
    )
    title = str(detail_data.get("title") or "深度皮肤研究报告").strip()
    summary = _clean_deep_report_summary(
        str(detail_data.get("summary") or ""),
        overview_json=ov,
        signal_names=sig_names,
    )
    markdown = str(detail_data.get("report_markdown") or "").strip()
    skin_img = str(
        detail_data.get("skin_image_url") or fallback_image_url or ""
    ).strip()
    raw_score = detail_data.get("overall_score")
    try:
        overall_score = int(raw_score) if raw_score is not None and str(raw_score).strip() != "" else None
    except (TypeError, ValueError):
        overall_score = None

    payload = dict(detail_data)
    payload["summary"] = summary
    payload.setdefault("report_id", report_id)
    payload.setdefault("task_id", task_id)
    payload.setdefault("skin_image_url", skin_img)
    payload.setdefault(
        "created_at",
        str(detail_data.get("created_at") or datetime.now(UTC).isoformat()),
    )

    try:
        async with db.acquire() as conn:
            await conn.execute(
                """
                INSERT INTO backend.deep_reports (
                    report_id, user_id, task_id, title, summary, content_markdown,
                    overall_score, signal_names_json, radar_dimensions_json, signals_json,
                    skin_image_url, read_status, payload_json
                ) VALUES (
                    $1, $2::uuid, $3, $4, $5, $6,
                    $7, $8::jsonb, $9::jsonb, $10::jsonb,
                    $11, 0, $12::jsonb
                )
                ON CONFLICT (report_id) DO UPDATE SET
                    title = EXCLUDED.title,
                    summary = EXCLUDED.summary,
                    content_markdown = EXCLUDED.content_markdown,
                    overall_score = EXCLUDED.overall_score,
                    signal_names_json = EXCLUDED.signal_names_json,
                    radar_dimensions_json = EXCLUDED.radar_dimensions_json,
                    signals_json = EXCLUDED.signals_json,
                    skin_image_url = EXCLUDED.skin_image_url,
                    payload_json = EXCLUDED.payload_json,
                    updated_at = NOW()
                """,
                report_id,
                tenant_key,
                task_id,
                title,
                summary,
                markdown,
                overall_score,
                json.dumps(sig_names, ensure_ascii=False),
                json.dumps(radar, ensure_ascii=False),
                json.dumps(signals, ensure_ascii=False),
                skin_img,
                json.dumps(payload, ensure_ascii=False),
            )
    except Exception as exc:
        logger.warning(
            "executor.deep_research persist backend.deep_reports failed: {}", exc
        )


def make_deep_research_executor(
    *,
    submitter: Any | None = None,
    deep_research_service: Any | None = None,
    runtime_task_repo: Any | None = None,
    activation_service: Any | None = None,
    personal_rag_store: PersonalRagStore | None = None,
    obligation_repo: Any | None = None,
    runtime: Any | None = None,
    document_repo: Any | None = None,
    skin_profile_repo: Any | None = None,
    dream_wakeup: Any | None = None,
) -> Callable[[TaskEnvelope], Awaitable[TaskExecutionResult]]:
    """向外部 Kafka MQ 投递 ''deep_research.requested'' 消息或直连外部 DeepResearch HTTP 接口生成报告。"""

    async def execute(task: TaskEnvelope) -> TaskExecutionResult:
        payload = task.payload
        tenant_key = str(payload.get("tenant_key") or task.tenant_key or "__default__")
        source_session_key = str(
            payload.get("origin_session_key")
            or payload.get("session_id")
            or payload.get("session_key")
            or task.session_key
            or ""
        ).strip()
        topic = str(
            payload.get("topic")
            or payload.get("user_query")
            or payload.get("query")
            or ""
        )

        if submitter is not None:
            try:
                return await submitter.submit(task)
            except Exception as exc:
                logger.warning(
                    "executor.deep_research MQ submit failed (no local fallback): {}",
                    exc,
                )
                return TaskExecutionResult.failed(
                    str(exc),
                    summary=f"deep_research MQ submit failed: {exc}",
                    details={"error_code": "MQ_SUBMIT_FAILED", "retryable": True},
                )

        base_url = (
            str(
                getattr(deep_research_service, "_base_url", None)
                or os.getenv("DEEP_RESEARCH_SERVICE_BASE_URL")
                or "https://deepresearch-test.onrunlab.com"
            )
            .strip()
            .rstrip("/")
        )
        if not base_url:
            err = "DEEP_RESEARCH_SERVICE_BASE_URL is not configured and MQ submitter is unavailable"
            logger.warning("executor.deep_research failed: {}", err)
            return TaskExecutionResult.failed(
                err,
                summary=f"深度研究报告生成失败（{err}），不要说报告已经生成。",
                details={
                    "error_code": "EXTERNAL_SERVICE_UNCONFIGURED",
                    "retryable": False,
                },
            )

        user_md = str(payload.get("user_md") or payload.get("profile_md") or "").strip()
        source_image_url = str(
            payload.get("source_image_url") or payload.get("image_url") or ""
        ).strip()
        image_analysis_task_id = str(
            payload.get("image_analysis_task_id") or payload.get("source_task_id") or ""
        ).strip()

        db = getattr(runtime_task_repo, "_db", None)
        if db is not None and hasattr(db, "acquire") and tenant_key:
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
                            user_md = doc_row["content_markdown"].strip()
                    sa_row = await conn.fetchrow(
                        """
                        SELECT task_id, image_url, created_at
                        FROM backend.skin_analyses
                        WHERE user_id::text = $1
                          AND deleted = FALSE
                          AND created_at >= NOW() - INTERVAL '24 hours'
                          AND COALESCE(payload_json::text, '') NOT LIKE '%未检测到面部%'
                          AND COALESCE(payload_json::text, '') NOT LIKE '%非面部自拍%'
                        ORDER BY created_at DESC
                        LIMIT 1
                        """,
                        tenant_key,
                    )
                    ma_row = await conn.fetchrow(
                        """
                        SELECT id::text AS asset_id, object_key, media_url, source_type, created_at
                        FROM backend.media_assets
                        WHERE user_id::text = $1
                          AND media_type = 'image'
                          AND source_type IN ('device_capture', 'app_chat_upload')
                          AND created_at >= NOW() - INTERVAL '24 hours'
                          AND deleted = FALSE
                        ORDER BY created_at DESC
                        LIMIT 1
                        """,
                        tenant_key,
                    )
                    sa_ts = sa_row.get("created_at") if hasattr(sa_row, "get") else None
                    ma_ts = ma_row.get("created_at") if hasattr(ma_row, "get") else None
                    newer_media_uploaded = isinstance(ma_ts, datetime) and (
                        not isinstance(sa_ts, datetime) or ma_ts > sa_ts
                    )
                    if newer_media_uploaded and hasattr(ma_row, "get"):
                        asset_id = ma_row.get("asset_id")
                        if isinstance(asset_id, str) and asset_id.strip():
                            source_image_url = f"/media/assets/{asset_id.strip()}"
                        image_analysis_task_id = ""
                    elif hasattr(sa_row, "get"):
                        if not source_image_url and isinstance(
                            sa_row.get("image_url"), str
                        ):
                            source_image_url = sa_row["image_url"].strip()
                        if not image_analysis_task_id and isinstance(
                            sa_row.get("task_id"), str
                        ):
                            image_analysis_task_id = sa_row["task_id"].strip()
            except Exception as exc:
                logger.debug("executor.deep_research context lookup skipped: {}", exc)

        source_image_url = await _resolve_reachable_image_url(
            db, tenant_key, source_image_url
        )

        if await _is_task_cancelled(db, task.task_id):
            return TaskExecutionResult.failed(
                "TASK_CANCELLED",
                summary="用户已取消深度报告生成",
                details={"cancelled": True, "retryable": True},
            )

        try:
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(60.0, connect=10.0), trust_env=False
            ) as client:
                report_id = task.task_id
                report_status = ""
                detail_data: dict[str, Any] = {}
                reused_existing = False
                if int(getattr(task, "attempt", 1) or 1) > 1:
                    try:
                        r_existing = await client.get(
                            f"{base_url}/api/deep-report/reports/{task.task_id}",
                            params={"user_id": tenant_key},
                        )
                        if r_existing.status_code == 200 and r_existing.content:
                            existing_json = r_existing.json()
                            ext_st = str(existing_json.get("status") or "").strip().lower()
                            if ext_st and ext_st not in ("error", "failed"):
                                report_id = str(
                                    existing_json.get("report_id") or task.task_id
                                ).strip()
                                report_status = ext_st
                                detail_data = existing_json
                                reused_existing = True
                    except (httpx.HTTPError, ValueError) as exc:
                        logger.debug(
                            "executor.deep_research retry pre-check skipped task_id={}: {}: {}",
                            task.task_id,
                            type(exc).__name__,
                            exc,
                        )

                if not reused_existing:
                    image_analysis_task_id = await _ensure_external_skin_analysis(
                        client,
                        db=db,
                        task_id=task.task_id,
                        tenant_key=tenant_key,
                        session_key=source_session_key,
                        source_image_url=source_image_url,
                        image_analysis_task_id=image_analysis_task_id,
                        topic=topic,
                        trace_id=str(getattr(task, "trace_id", "") or ""),
                    )

                    if await _is_task_cancelled(db, task.task_id):
                        return TaskExecutionResult.failed(
                            "TASK_CANCELLED",
                            summary="用户已取消深度报告生成",
                            details={"cancelled": True, "retryable": True},
                        )

                    req_body = {
                        "task_id": task.task_id,
                        "user_id": tenant_key,
                        "session_id": source_session_key or f"main:{tenant_key}",
                        "user_query": topic or "请生成面部深度护肤研究报告",
                        "user_md": user_md or f"# 用户面部护肤档案 ({tenant_key})",
                        "source_image_url": source_image_url,
                        "image_analysis_task_id": image_analysis_task_id,
                        "trace_id": str(task.trace_id or task.task_id),
                    }

                    resp = await client.post(
                        f"{base_url}/api/deep-report/generate", json=req_body
                    )
                    if resp.status_code not in (200, 201, 202):
                        raise RuntimeError(
                            f"DeepResearch POST /api/deep-report/generate failed: status={resp.status_code} body={resp.text[:300]}"
                        )
                    data = resp.json() if resp.content else {}
                    report_id = str(data.get("report_id") or task.task_id).strip()
                    report_status = str(data.get("status") or "running").strip().lower()
                    detail_data = data

                if report_status == "completed" and not detail_data.get("report_markdown"):
                    try:
                        r_detail = await client.get(
                            f"{base_url}/api/deep-report/reports/{report_id}",
                            params={"user_id": tenant_key},
                        )
                        if r_detail.status_code == 200:
                            detail_data = r_detail.json()
                    except (httpx.HTTPError, ValueError) as exc:
                        logger.warning(
                            "executor.deep_research detail fetch warning report_id={}: {}: {}",
                            report_id,
                            type(exc).__name__,
                            exc,
                        )
                elif report_status not in ("completed", "error", "failed"):
                    init_stage, init_pct = _map_external_progress(
                        report_status,
                        detail_data.get("stage"),
                        max(10, int(detail_data.get("progress") or 10)),
                    )
                    await _update_backend_task(
                        db,
                        task.task_id,
                        status="progress",
                        stage=init_stage,
                        progress_percent=init_pct,
                    )
                    last_pct = init_pct
                    last_stage = init_stage
                    for _ in range(_MAX_POLL_ATTEMPTS):
                        await asyncio.sleep(_POLL_INTERVAL_SECONDS)
                        if await _is_task_cancelled(db, task.task_id):
                            return TaskExecutionResult.failed(
                                "TASK_CANCELLED",
                                summary="用户已取消深度报告生成",
                                details={"cancelled": True, "retryable": True},
                            )
                        try:
                            r_poll = await client.get(
                                f"{base_url}/api/deep-report/reports/{report_id}",
                                params={"user_id": tenant_key},
                            )
                        except (httpx.HTTPError, asyncio.TimeoutError, ValueError) as poll_exc:
                            logger.warning(
                                "executor.deep_research poll warning report_id={}: {}: {}",
                                report_id,
                                type(poll_exc).__name__,
                                poll_exc,
                            )
                            continue
                        if r_poll.status_code != 200:
                            continue
                        poll_json = r_poll.json() if r_poll.content else {}
                        report_status = (
                            str(poll_json.get("status") or report_status)
                            .strip()
                            .lower()
                        )
                        detail_data = poll_json
                        if report_status in ("completed", "error", "failed"):
                            break
                        mapped_stage, mapped_pct = _map_external_progress(
                            report_status,
                            poll_json.get("stage"),
                            poll_json.get("progress"),
                        )
                        if mapped_pct > last_pct or mapped_stage != last_stage:
                            last_pct = max(last_pct, mapped_pct)
                            last_stage = mapped_stage
                            await _update_backend_task(
                                db,
                                task.task_id,
                                status="progress",
                                stage=last_stage,
                                progress_percent=last_pct,
                            )
        except Exception as exc:
            err = str(exc).strip() or f"{type(exc).__name__}"
            logger.warning(
                "executor.deep_research external HTTP invocation failed ({}): {}",
                type(exc).__name__,
                err,
            )
            await _update_backend_task(
                db,
                task.task_id,
                status="failed",
                failure_code="EXTERNAL_SERVICE_ERROR",
                failure_message=f"深度报告生成失败：{err[:180]}",
            )
            return TaskExecutionResult.failed(
                err,
                summary=f"深度研究报告生成失败（{err}），请告知用户稍后重试，不要说报告已经生成。",
                details={"error_code": "EXTERNAL_SERVICE_ERROR", "retryable": True},
            )

        if report_status == "completed":
            await _persist_completed_deep_report(
                db,
                report_id=report_id,
                task_id=task.task_id,
                tenant_key=tenant_key,
                detail_data=detail_data,
                fallback_image_url=source_image_url,
            )

            rag_store = personal_rag_store or (
                PersonalRagStore(db) if db is not None else None
            )
            if rag_store is not None and isinstance(detail_data, dict):
                try:
                    created_at = str(detail_data.get("created_at") or "")
                    md_text, md_meta = format_deep_report_markdown(
                        report_id=report_id,
                        user_id=tenant_key,
                        created_at=created_at,
                        report_payload=detail_data,
                        image_analysis_task_id=image_analysis_task_id,
                    )
                    await ingest_external_report_to_personal_rag(
                        rag_store,
                        tenant_key=tenant_key,
                        report_kind="deep_report",
                        report_id=report_id,
                        doc_name=f"面部深度护肤研究报告_{created_at[:10] or 'latest'}_{report_id}.md",
                        markdown=md_text,
                        metadata=md_meta,
                        recorded_at=created_at or None,
                    )
                except Exception as exc:
                    logger.warning(
                        "executor.deep_research auto-ingest to PersonalRagStore failed: {}",
                        exc,
                    )

            summary = str(
                detail_data.get("summary")
                or f"面部深度护肤报告已生成（report_id={report_id}）"
            )
            await _update_backend_task(
                db,
                task.task_id,
                status="completed",
                stage="formatting",
                progress_percent=100,
                content_id=report_id,
                result_summary=summary,
            )

            if obligation_repo is not None and runtime is not None and tenant_key:
                try:
                    from Mojing.runtime.obligations import (
                        DEPENDENCY_DEEP_REPORT_SUCCEEDED,
                        dispatch_obligations_for_dependency,
                    )
                    from Mojing.services.skin_profile_context import (
                        resolve_latest_skin_profile_context,
                    )

                    skin_profile_ctx = await resolve_latest_skin_profile_context(
                        tenant_key=tenant_key,
                        runtime_task_repo=runtime_task_repo,
                        skin_profile_repo=skin_profile_repo,
                        source_task_id=image_analysis_task_id,
                    )
                    await dispatch_obligations_for_dependency(
                        obligation_repo=obligation_repo,
                        runtime=runtime,
                        tenant_key=tenant_key,
                        dependency_type=DEPENDENCY_DEEP_REPORT_SUCCEEDED,
                        source_session_key=source_session_key,
                        profile_id=skin_profile_ctx.get("profile_id"),
                        source_task_id=task.task_id,
                        dependency_business_ref_type="deep_report_result",
                        dependency_business_ref_id=report_id,
                        document_repo=document_repo,
                        skin_profile_context=skin_profile_ctx,
                    )
                except Exception as exc:
                    logger.warning(
                        "executor.deep_research obligation dispatch failed: {}", exc
                    )

            emit_signal = getattr(dream_wakeup, "emit_business_signal", None)
            if callable(emit_signal) and tenant_key:
                try:
                    await emit_signal(
                        tenant_key=tenant_key,
                        signal_type="deep_report_completed",
                        source_id=report_id,
                        reason="deep report completed",
                    )
                except Exception as exc:
                    logger.warning(
                        "executor.deep_research dream wakeup signal failed: {}", exc
                    )

            if activation_service is not None and source_session_key:
                try:
                    act = build_deep_report_completion_activation(
                        tenant_key=tenant_key,
                        source_session_key=source_session_key,
                        report_id=report_id,
                        task_id=task.task_id,
                    )
                    await activation_service.enqueue(act)
                except Exception as exc:
                    logger.warning(
                        "executor.deep_research activation enqueue failed: {}", exc
                    )

            output_patch = {
                "deepResearch": {
                    "report_id": report_id,
                    "business_ref_type": "deep_report_result",
                    "business_ref_id": report_id,
                    "status": "completed",
                }
            }
            return TaskExecutionResult.succeeded(
                summary=summary,
                details={
                    "report_id": report_id,
                    "business_ref_type": "deep_report_result",
                    "business_ref_id": report_id,
                    "output_json": output_patch,
                    "deepResearch": output_patch["deepResearch"],
                },
            )

        ext_stage = str(detail_data.get("stage") or report_status or "timeout").strip()
        fail_code = (
            ext_stage.upper()
            if report_status in ("error", "failed")
            else "DEEP_REPORT_TIMEOUT"
        )
        fail_msg = (
            f"深度报告生成失败：{ext_stage or '外部服务异常'}"
            if report_status in ("error", "failed")
            else "深度报告生成超时，请稍后重试"
        )
        await _update_backend_task(
            db,
            task.task_id,
            status="failed",
            stage=ext_stage,
            failure_code=fail_code,
            failure_message=fail_msg,
        )
        return TaskExecutionResult.failed(
            fail_code,
            summary=f"{fail_msg}，请告知用户稍后重试，不要说报告已经生成。",
            details={
                "error_code": fail_code,
                "report_id": report_id,
                "retryable": True,
            },
        )

    return execute
