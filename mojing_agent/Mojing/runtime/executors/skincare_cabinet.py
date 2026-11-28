from __future__ import annotations

import base64
import inspect
import io
import os
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import httpx
from loguru import logger

from Mojing.runtime.task_protocol import TaskEnvelope, TaskExecutionResult

_CJK_FONT_CANDIDATES = (
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/usr/share/fonts/opentype/unifont/unifont_jp.otf",
    "/usr/share/fonts/opentype/unifont/unifont.otf",
)


class _SkinVaultImageRecognizeError(RuntimeError):
    def __init__(self, code: str, detail: str) -> None:
        super().__init__(detail)
        self.code = code
        self.detail = detail


def _skinvault_base_url() -> str:
    return (
        str(
            os.getenv("SKINVAULT_SERVICE_BASE_URL")
            or os.getenv("SKINCARE_CABINET_SERVICE_BASE_URL")
            or os.getenv("SKINVAULT_BASE_URL")
            or ""
        )
        .strip()
        .rstrip("/")
    )


def _decode_data_image_url(data_url: str) -> tuple[bytes, str, str] | None:
    if not data_url.startswith("data:image/") or ";base64," not in data_url:
        return None
    header, b64_body = data_url.split(";base64,", 1)
    mime = header[5:].strip().lower() or "image/jpeg"
    ext = {"image/png": "png", "image/webp": "webp"}.get(mime, "jpg")
    try:
        raw = base64.b64decode(b64_body.strip(), validate=False)
    except Exception as exc:
        raise _SkinVaultImageRecognizeError("image_base64_decode_failed", str(exc)) from exc
    if not raw:
        raise _SkinVaultImageRecognizeError("image_base64_empty", "decoded base64 image is empty")
    return raw, mime, f"product.{ext}"


def _render_product_query_card_jpeg(
    brand: str,
    product_name: str,
    *,
    category: str = "",
    spec: str = "",
) -> bytes:
    from PIL import Image, ImageDraw, ImageFont

    font_path = next((p for p in _CJK_FONT_CANDIDATES if Path(p).is_file()), "")
    if not font_path:
        raise RuntimeError("No CJK TrueType/OpenType font found for product card rendering")

    font_lg = ImageFont.truetype(font_path, 36)
    font_md = ImageFont.truetype(font_path, 28)
    img = Image.new("RGB", (640, 480), color=(255, 255, 255))
    draw = ImageDraw.Draw(img)
    draw.rectangle([40, 40, 600, 440], outline=(40, 40, 40), width=3)
    draw.text((72, 130), f"品牌：{brand.strip()}", font=font_lg, fill=(0, 0, 0))
    draw.text((72, 210), f"产品名称：{product_name.strip()}", font=font_lg, fill=(0, 0, 0))
    cat_label = category.strip() or "护肤品"
    draw.text((72, 290), f"品类：{cat_label}", font=font_md, fill=(60, 60, 60))
    if spec.strip():
        draw.text((72, 345), f"规格：{spec.strip()}", font=font_md, fill=(60, 60, 60))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=92)
    return buf.getvalue()


async def _cleanup_remote_skinvault_draft(
    client: httpx.AsyncClient,
    *,
    base_url: str,
    remote_id: str,
    user_id: str,
) -> None:
    if not remote_id or remote_id in {"0", "None"} or not user_id:
        return
    try:
        await client.delete(
            f"{base_url}/api/cabinet/products/{remote_id}",
            params={"user_id": user_id},
        )
    except Exception as exc:
        logger.debug("executor.skincare_cabinet remote draft cleanup skipped id={}: {}", remote_id, exc)


async def _call_skinvault_recognize_bytes(
    *,
    base_url: str,
    image_bytes: bytes,
    filename: str,
    mime_type: str,
    user_id: str,
    client: httpx.AsyncClient | None = None,
) -> dict[str, Any] | None:
    async def _post(c: httpx.AsyncClient) -> dict[str, Any] | None:
        resp = await c.post(
            f"{base_url}/api/v2/cabinet/recognize",
            data={"recognitionMode": "agent", "user_id": user_id},
            files={"image": (filename, image_bytes, mime_type)},
        )
        if resp.status_code >= 400:
            logger.warning(
                "executor.skincare_cabinet recognize upstream failed: status={} body={}",
                resp.status_code,
                (resp.text or "")[:200],
            )
            raise _SkinVaultImageRecognizeError(
                f"skinvault_recognize_http_{resp.status_code}",
                f"SkinVault recognize returned HTTP {resp.status_code}",
            )
        data = resp.json() if resp.content else {}
        if isinstance(data, dict):
            inner = data.get("data") or data.get("product") or data
            if isinstance(inner, dict):
                if str(inner.get("recognitionStatus") or "").strip().lower() == "unrecognized":
                    return None
                remote_id = str(inner.get("id") or "").strip()
                if remote_id:
                    await _cleanup_remote_skinvault_draft(
                        c, base_url=base_url, remote_id=remote_id, user_id=user_id
                    )
                return inner
        return None

    if client is not None:
        return await _post(client)
    async with httpx.AsyncClient(
        timeout=httpx.Timeout(180.0, connect=10.0),
        trust_env=False,
        follow_redirects=True,
    ) as owned_client:
        return await _post(owned_client)


async def _recognize_skinvault_image(
    *,
    image_url: str,
    user_id: str,
) -> dict[str, Any] | None:
    base_url = _skinvault_base_url()
    clean_img = str(image_url or "").strip()
    if not base_url or not clean_img:
        return None

    decoded = _decode_data_image_url(clean_img)
    if decoded is not None:
        raw_bytes, mime, filename = decoded
        try:
            return await _call_skinvault_recognize_bytes(
                base_url=base_url,
                image_bytes=raw_bytes,
                filename=filename,
                mime_type=mime,
                user_id=user_id,
            )
        except _SkinVaultImageRecognizeError:
            raise
        except Exception as exc:
            logger.warning("executor.skincare_cabinet base64 recognize failed: {}", exc)
            raise _SkinVaultImageRecognizeError(
                "skinvault_recognize_network_error", str(exc)
            ) from exc

    if not clean_img.startswith(("http://", "https://")):
        return None

    from Mojing.services.image_download import (
        ImageDownloadError,
        fresh_download_url,
        needs_fresh_download_url,
    )

    download_url = clean_img
    if needs_fresh_download_url(clean_img):
        try:
            download_url = await fresh_download_url(clean_img, user_id=user_id or None)
        except ImageDownloadError as exc:
            logger.warning(
                "executor.skincare_cabinet image presign failed: err={}",
                exc,
            )
            raise _SkinVaultImageRecognizeError("image_presign_failed", str(exc)) from exc

    try:
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(180.0, connect=10.0),
            trust_env=False,
            follow_redirects=True,
        ) as client:
            img_resp = None
            for attempt in range(2):
                try:
                    img_resp = await client.get(download_url)
                    break
                except httpx.TransportError:
                    if attempt == 1:
                        raise
            assert img_resp is not None
            if img_resp.status_code >= 400 or not img_resp.content:
                logger.warning(
                    "executor.skincare_cabinet image download failed: status={} bytes={}",
                    img_resp.status_code,
                    len(img_resp.content or b""),
                )
                raise _SkinVaultImageRecognizeError(
                    f"image_download_http_{img_resp.status_code}",
                    f"image download returned HTTP {img_resp.status_code}",
                )
            return await _call_skinvault_recognize_bytes(
                base_url=base_url,
                image_bytes=img_resp.content,
                filename="product.jpg",
                mime_type="image/jpeg",
                user_id=user_id,
                client=client,
            )
    except _SkinVaultImageRecognizeError:
        raise
    except Exception as exc:
        logger.warning("executor.skincare_cabinet skinvault recognize failed: {}", exc)
        raise _SkinVaultImageRecognizeError(
            "skinvault_recognize_network_error", str(exc)
        ) from exc


async def _lookup_local_skinvault_rag(
    db: Any,
    *,
    brand: str,
    product_name: str,
) -> dict[str, Any] | None:
    if db is None:
        return None
    query = f"{brand} {product_name}".strip()
    if not query:
        return None
    try:
        from Mojing.rag.skinvault_retriever import SkinVaultRetriever

        chunks = await SkinVaultRetriever(db).search(query, top_k=3)
    except Exception as exc:
        logger.warning("executor.skincare_cabinet local rag lookup failed: {}", exc)
        return None
    for chunk in chunks:
        if float(getattr(chunk, "score", 0.0) or 0.0) < 2.0:
            continue
        meta = getattr(chunk, "metadata", None) or {}
        ingredients = [
            str(x).strip() for x in (meta.get("ingredients") or []) if str(x).strip()
        ]
        if ingredients:
            return {
                "core_ingredients": ingredients,
                "category": "",
                "core_efficacy": [],
                "risk_ingredients": [],
            }
    return None


async def _lookup_skinvault_product(
    brand: str,
    product_name: str,
    *,
    image_url: str = "",
    category: str = "",
    spec: str = "",
    user_id: str = "",
    db: Any = None,
) -> dict[str, Any] | None:
    if image_url:
        recognized = await _recognize_skinvault_image(
            image_url=image_url, user_id=user_id
        )
        if recognized is not None:
            return recognized
    base_url = _skinvault_base_url()
    if base_url and brand.strip() and product_name.strip():
        try:
            card_bytes = _render_product_query_card_jpeg(
                brand=brand,
                product_name=product_name,
                category=category,
                spec=spec,
            )
            recognized = await _call_skinvault_recognize_bytes(
                base_url=base_url,
                image_bytes=card_bytes,
                filename="product_card.jpg",
                mime_type="image/jpeg",
                user_id=user_id,
            )
            if recognized is not None:
                return recognized
        except _SkinVaultImageRecognizeError:
            raise
        except Exception as exc:
            logger.warning("executor.skincare_cabinet text card recognize failed: {}", exc)
    return await _lookup_local_skinvault_rag(
        db, brand=brand, product_name=product_name
    )


def make_cabinet_product_research_executor(
    *,
    mq_submitter: object | None = None,
    skincare_cabinet_service: Any | None = None,
    runtime_task_repo: Any | None = None,
    completion_coordinator: Any | None = None,
) -> Callable[[TaskEnvelope], Awaitable[TaskExecutionResult]]:

    async def execute(task: TaskEnvelope) -> TaskExecutionResult:
        if mq_submitter is not None:
            try:
                submitted = mq_submitter.submit(task)  # type: ignore[attr-defined]
                if inspect.isawaitable(submitted):
                    return await submitted
                return submitted
            except Exception as exc:
                logger.error(
                    "executor.skincare_cabinet MQ submit failed: task_id={} err={}",
                    task.task_id,
                    exc,
                )
                return TaskExecutionResult.failed(
                    "mq_submit_failed",
                    summary="护肤品调研任务投递队列失败，等待重试。",
                    details={
                        "error_code": "MQ_SUBMIT_FAILED",
                        "retryable": True,
                        "detail": str(exc),
                    },
                )

        logger.info(
            "executor.skincare_cabinet executing local product save (MQ disabled)"
        )
        payload = dict(task.payload or {})
        tenant_key = str(task.tenant_key or payload.get("tenant_key") or "").strip()
        brand = str(payload.get("brand") or "").strip()
        product_name = str(
            payload.get("product_name") or payload.get("productName") or ""
        ).strip()
        if not brand or not product_name:
            return TaskExecutionResult.failed(
                "missing_product_identity",
                summary="brand and product_name are required for skincare cabinet research",
            )

        if skincare_cabinet_service is None or not hasattr(
            skincare_cabinet_service, "save_researched_product"
        ):
            return TaskExecutionResult.failed(
                "cabinet_save_unavailable",
                summary="护肤柜写入未完成，不要说已经加入护肤柜。",
            )

        core_ingredients = [
            str(x).strip()
            for x in (payload.get("core_ingredients") or [])
            if str(x).strip()
        ]
        core_efficacy = payload.get("core_efficacy") or []
        category = str(payload.get("category") or "")
        specifications = str(payload.get("specifications") or payload.get("spec") or "")
        commercial_image = str(
            payload.get("commercial_image") or payload.get("commercialImg") or ""
        )
        risk_ingredients = payload.get("risk_ingredients") or []
        image_url = str(
            payload.get("image_url") or payload.get("imageUrl") or ""
        )
        image_recognize_err: _SkinVaultImageRecognizeError | None = None
        if not core_ingredients:
            try:
                looked_up = await _lookup_skinvault_product(
                    brand,
                    product_name,
                    image_url=image_url,
                    category=category,
                    spec=specifications,
                    user_id=tenant_key,
                    db=getattr(skincare_cabinet_service, "_db", None),
                )
            except _SkinVaultImageRecognizeError as exc:
                image_recognize_err = exc
                looked_up = await _lookup_local_skinvault_rag(
                    getattr(skincare_cabinet_service, "_db", None),
                    brand=brand,
                    product_name=product_name,
                )
            if isinstance(looked_up, dict):
                core_ingredients = [
                    str(x).strip()
                    for x in (
                        looked_up.get("core_ingredients")
                        or looked_up.get("coreIngredients")
                        or []
                    )
                    if str(x).strip()
                ]
                if not core_efficacy:
                    core_efficacy = (
                        looked_up.get("core_efficacy")
                        or looked_up.get("efficacy_tags")
                        or looked_up.get("efficacyTags")
                        or []
                    )
                if not category:
                    category = str(looked_up.get("category") or "")
                if not specifications:
                    specifications = str(
                        looked_up.get("specifications") or looked_up.get("spec") or ""
                    )
                if not commercial_image:
                    commercial_image = str(
                        looked_up.get("commercial_image")
                        or looked_up.get("commercialImg")
                        or ""
                    )
                if not risk_ingredients:
                    risk_ingredients = (
                        looked_up.get("risk_ingredients")
                        or looked_up.get("riskIngredients")
                        or []
                    )
        if not core_ingredients:
            if image_recognize_err is not None:
                return TaskExecutionResult.failed(
                    image_recognize_err.code,
                    summary=f"护肤品图片识别调用失败（{image_recognize_err.code}），请稍后重试。",
                    details={
                        "error_code": image_recognize_err.code,
                        "detail": image_recognize_err.detail,
                        "retryable": True,
                    },
                )
            return TaskExecutionResult.failed(
                "product_not_found",
                summary=f"未在成分库中检索到【{brand} {product_name}】，请核对品牌与产品全称或拍照识别后再试，暂不写入空壳记录。",
            )

        try:
            product_id = await skincare_cabinet_service.save_researched_product(
                user_id=tenant_key,
                brand=brand,
                product_name=product_name,
                category=category,
                core_efficacy=core_efficacy,
                core_ingredients=core_ingredients,
                risk_ingredients=risk_ingredients,
                commercial_image=commercial_image,
                specifications=specifications,
                image_url=image_url,
            )
        except Exception as exc:
            logger.warning("executor.skincare_cabinet local save failed: {}", exc)
            return TaskExecutionResult.failed(
                "cabinet_save_failed",
                summary="护肤柜写入失败，不要说已经加入护肤柜。",
            )
        saved_id = str(product_id or "").strip()
        if saved_id in {"", "0", "None"}:
            return TaskExecutionResult.failed(
                "cabinet_save_failed",
                summary="护肤柜写入失败，不要说已经加入护肤柜。",
            )

        summary = f"{brand} {product_name} 的资料已整理完成，已加入护肤柜。"
        output_patch = {
            "skincareCabinet": {
                "status": "completed",
                "business_ref_id": saved_id,
                "product": {
                    "id": saved_id,
                    "brand": brand,
                    "product_name": product_name,
                    "in_cabinet": 1,
                },
            }
        }

        if completion_coordinator is not None:
            try:
                await completion_coordinator.handle_completed(
                    envelope={
                        "task_id": task.task_id,
                        "user_id": tenant_key,
                        "session_id": task.session_key,
                    },
                    payload={
                        "task_id": task.task_id,
                        "user_id": tenant_key,
                        "session_id": task.session_key,
                        "brand": brand,
                        "product_name": product_name,
                        "business_ref_type": "skincare_cabinet_product",
                        "business_ref_id": saved_id,
                        "result_summary": summary,
                    },
                    output_patch=output_patch,
                )
            except Exception as exc:
                logger.warning(
                    "executor.skincare_cabinet completion_coordinator failed task_id={}: {}",
                    task.task_id,
                    exc,
                )

        return TaskExecutionResult.succeeded(
            summary=summary,
            details={
                "product_id": saved_id,
                "external_job_id": saved_id,
                "business_ref_type": "skincare_cabinet_product",
                "business_ref_id": saved_id,
                "output_json": output_patch,
                "status": "succeeded",
            },
        )

    return execute


def make_cabinet_product_record_executor(
    *,
    cabinet_repo,
) -> Callable[[TaskEnvelope], Awaitable[TaskExecutionResult]]:

    async def execute(task: TaskEnvelope) -> TaskExecutionResult:
        payload = dict(task.payload or {})
        tenant_key = str(task.tenant_key or payload.get("tenant_key") or "").strip()
        product_id = str(payload.get("product_id") or "").strip()
        if (
            not product_id
            or product_id in {"0", "None"}
            or (product_id.lstrip("-").isdigit() and int(product_id) <= 0)
            or not tenant_key
        ):
            return TaskExecutionResult.failed(
                "invalid product_id or tenant_key",
                summary="cabinet product record invalid input",
            )

        user_id = tenant_key
        try:
            existing = await cabinet_repo.get(product_id=product_id, user_id=user_id)
        except Exception as exc:
            return TaskExecutionResult.failed(
                "skincare cabinet query failed",
                summary="cabinet product record query failed",
                details={"product_id": product_id, "reason": type(exc).__name__},
            )
        if existing is None:
            return TaskExecutionResult.failed(
                "skincare cabinet product not found",
                summary="cabinet product record product not found",
                details={"product_id": product_id},
            )
        if int(existing.get("in_cabinet") or 0) == 1:
            return TaskExecutionResult.noop(
                summary="cabinet product already in cabinet",
                details={"product_id": product_id, "in_cabinet": 1},
            )

        usage_status = str(payload.get("usage_status") or "").strip() or None
        updated = await cabinet_repo.mark_in_cabinet(
            product_id=product_id,
            user_id=user_id,
            usage_status=usage_status,
        )
        if updated is None:
            return TaskExecutionResult.failed(
                "failed to update skincare cabinet product",
                summary="cabinet product record update failed",
                details={"product_id": product_id},
            )
        return TaskExecutionResult.succeeded(
            summary="cabinet product recorded in cabinet",
            details={
                "product_id": product_id,
                "in_cabinet": 1,
                "brand": updated.get("brand"),
                "product_name": updated.get("product_name"),
            },
        )

    return execute
