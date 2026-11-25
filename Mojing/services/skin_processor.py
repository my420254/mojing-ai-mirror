"""通过外部 SkinProcessor HTTP 接口读取用户皮肤档案与测肤维度摘要。"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from loguru import logger

from Mojing.infra.json_utils import parse_json_safe
from Mojing.services._pg_helpers import is_uuid, parse_json_dict, parse_json_list
from Mojing.storage.database import Database
from Mojing.storage.document_block_meta_repo import DocumentBlockMetaRepository

_SKIN_BLOCK_DOCUMENT_ID = "USER.md"
_SKIN_BLOCK_KEY = "Learned Skin Profile"


class SkinProcessorProfileService:
    """对接 SkinProcessor 微服务 HTTP 接口的隔离边界适配层。

    完整的图像测肤原始资产由 SkinProcessor 独立拥有与管理；Agent 仅凭精确任务 ID
    按需向其拉取指定次测肤结果，并在自身元数据中仅保存 USER.md 同步游标。
    """

    def __init__(
        self,
        db: Database,
        *,
        base_url: str = "",
        timeout_s: float = 5.0,
        transport: Any | None = None,
    ) -> None:
        self._db = db
        self._block_meta_repo = DocumentBlockMetaRepository(db)
        self._base_url = str(base_url or "").strip().rstrip("/")
        self._timeout_s = max(1.0, float(timeout_s or 5.0))
        self._transport = transport
        self._profile_tenants: dict[str, str] = {}
        self._local_profiles: dict[str, dict[str, Any]] = {}

    def register_local_profile(self, profile: dict[str, Any]) -> None:
        profile_id = str(profile.get("profile_id") or "").strip()
        tenant_key = str(profile.get("tenant_key") or "").strip()
        task_id = str(
            profile.get("analysis_id") or profile.get("task_id") or ""
        ).strip()
        if profile_id and tenant_key:
            self._profile_tenants[profile_id] = tenant_key
        if profile_id:
            self._local_profiles[profile_id] = profile
        if task_id:
            self._local_profiles[task_id] = profile
        if tenant_key and task_id:
            self._local_profiles[f"{tenant_key}:{task_id}"] = profile

    @property
    def enabled(self) -> bool:
        return bool(self._base_url)

    async def find_pending(self, tenant_key: str) -> dict[str, Any] | None:
        # SkinProcessor 精确查询强制依赖 task/session/message ID 关联，
        # Agent 侧不再按 tenant 跨库全表扫描外部服务专属 Schema。
        del tenant_key
        return None

    async def find_pending_for_request(
        self,
        *,
        tenant_key: str,
        task_id: str,
        session_id: str,
        message_id: str,
    ) -> dict[str, Any] | None:
        meta = await self.get_block_meta(tenant_key, _SKIN_BLOCK_KEY)
        last_profile_id = str((meta or {}).get("last_profile_id") or "").strip() or None
        row = await self._fetch_profile(
            tenant_key=tenant_key,
            task_id=task_id,
            session_id=session_id,
            message_id=message_id,
        )
        if (
            row is not None
            and last_profile_id
            and str(row.get("profile_id") or "") == last_profile_id
        ):
            return None
        return row

    async def get_service_contents_for_task(
        self,
        task: Any,
        *,
        tenant_key: str,
    ) -> dict[str, Any] | None:
        """读取 SkinProcessor 针对指定任务产出的完整服务端结构化分析响应。"""

        payload = _task_payload(task)
        task_id = _task_text(task, "task_id")
        user_id = _task_text(task, "tenant_key") or str(tenant_key or "").strip()
        session_id = (
            _text(payload.get("origin_session_key"))
            or _text(payload.get("session_id"))
            or _task_text(task, "session_key")
        )
        message_id = (
            _text(payload.get("message_id")) or _text(payload.get("job_id")) or task_id
        )
        if not task_id or not user_id or not session_id or not message_id:
            return None
        res = await self._get_service_contents(
            task_id=task_id,
            user_id=user_id,
            session_id=session_id,
            message_id=message_id,
        )
        if res is not None:
            return res
        local = self._local_profiles.get(task_id) or self._local_profiles.get(
            f"{user_id}:{task_id}"
        )
        if local is not None:
            return {
                "service_task": {
                    "id": 1,
                    "task_id": task_id,
                    "status": "completed",
                    "stage": "completed",
                    "input_params": {
                        "task_id": task_id,
                        "user_id": user_id,
                        "session_id": session_id,
                        "message_id": message_id,
                    },
                },
                "service_contents": [
                    {
                        "id": local.get("profile_id") or 1,
                        "content_type": "skin_analysis_result",
                        "formatted_content_json": {
                            "tab1_radar": {
                                "skinAttribute": local.get("skin_attribute_json") or {},
                                "overallState": local.get("overall_state") or "",
                                "advantages": local.get("advantages_json") or [],
                                "radarDimensions": local.get("radar_dimensions_json")
                                or [],
                            },
                            "tab2_signals": {
                                "signals": local.get("signals_json") or [],
                            },
                        },
                    }
                ],
            }
        return None

    async def get_latest(self, tenant_key: str) -> dict[str, Any] | None:
        return await self._pg_fetch_profile(tenant_key=str(tenant_key or "").strip())

    async def has_profile_since(
        self,
        *,
        tenant_key: str,
        since: str | datetime,
        image_id: str | None = None,
        image_ref: str | None = None,
        message_id: str | None = None,
    ) -> bool:
        row = await self.find_profile_since(
            tenant_key=tenant_key,
            since=since,
            image_id=image_id,
            image_ref=image_ref,
            message_id=message_id,
        )
        return row is not None

    async def find_profile_since(
        self,
        *,
        tenant_key: str,
        since: str | datetime,
        image_id: str | None = None,
        image_ref: str | None = None,
        message_id: str | None = None,
        business_ref_id: str | None = None,
        task_id: str | None = None,
        session_id: str | None = None,
    ) -> dict[str, Any] | None:
        del since, image_id, image_ref
        profile = await self._fetch_profile(
            tenant_key=tenant_key,
            task_id=task_id,
            session_id=session_id,
            message_id=message_id,
        )
        if profile is not None:
            return profile
        if business_ref_id and str(business_ref_id) in self._local_profiles:
            return self._local_profiles[str(business_ref_id)]
        if task_id and str(task_id) in self._local_profiles:
            return self._local_profiles[str(task_id)]
        return await self._pg_fetch_profile(tenant_key=tenant_key, task_id=task_id)

    async def mark_synced(self, profile_id: int | str, *, sync_reason: str) -> None:
        await self._update_profile_sync_status(
            profile_id, status="synced", sync_reason=sync_reason
        )

    async def mark_skipped(self, profile_id: int | str, *, sync_reason: str) -> None:
        await self._update_profile_sync_status(
            profile_id, status="skipped", sync_reason=sync_reason
        )

    async def mark_failed(self, profile_id: int | str, *, error: str) -> None:
        await self._update_profile_sync_status(profile_id, status="failed", error=error)

    async def get_block_meta(
        self, tenant_key: str, block_name: str
    ) -> dict[str, Any] | None:
        meta = await self._block_meta_repo.get_block_meta(
            tenant_key=tenant_key,
            document_name=_SKIN_BLOCK_DOCUMENT_ID,
            block_name=block_name,
        )
        if meta is None:
            return None
        return {
            **meta,
            "last_profile_id": meta.get("last_profile_id") or meta.get("source_ref_id"),
        }

    async def upsert_block_meta(
        self,
        *,
        tenant_key: str,
        block_name: str,
        last_writer: str,
        last_profile_id: int | str | None,
        content_hash: str,
    ) -> None:
        profile_id = str(last_profile_id or "").strip()
        metadata = {
            "last_writer": last_writer,
            "last_profile_id": profile_id,
            "content_hash": content_hash,
        }
        await self._block_meta_repo.upsert_block_meta(
            tenant_key=tenant_key,
            document_name=_SKIN_BLOCK_DOCUMENT_ID,
            block_name=block_name,
            block_type="skin_profile",
            source_ref_type="skin_analysis_result",
            source_ref_id=profile_id,
            sync_status="synced",
            metadata=metadata,
        )

    async def list_profiles_in_range(
        self,
        tenant_key: str,
        start: datetime,
        end: datetime,
    ) -> list[dict[str, Any]]:
        clean_uid = str(tenant_key or "").strip()
        if not is_uuid(clean_uid):
            return []
        sql = """
            SELECT analysis_id, user_id, task_id, session_id, message_id,
                   overall_score, skin_type, summary, issues_json,
                   radar_dimensions_json, image_url, is_partial_face, payload_json, created_at
            FROM backend.skin_analyses
            WHERE user_id = $1::uuid AND deleted = FALSE
              AND created_at >= $2 AND created_at <= $3
            ORDER BY created_at DESC
            LIMIT 20
        """
        try:
            async with self._db.acquire() as conn:
                rows = await conn.fetch(sql, clean_uid, start, end)
            return [item for item in (self._row_to_profile(r) for r in rows) if item]
        except Exception as exc:
            logger.warning("PG skin_analyses range lookup failed: {}", exc)
            return []

    async def _pg_fetch_profile(
        self,
        *,
        tenant_key: str,
        task_id: str | None = None,
    ) -> dict[str, Any] | None:
        clean_uid = str(tenant_key or "").strip()
        if not is_uuid(clean_uid):
            return None
        clean_task = str(task_id or "").strip()
        try:
            async with self._db.acquire() as conn:
                if clean_task:
                    row = await conn.fetchrow(
                        """
                        SELECT analysis_id, user_id, task_id, session_id, message_id,
                               overall_score, skin_type, summary, issues_json,
                               radar_dimensions_json, image_url, is_partial_face, payload_json, created_at
                        FROM backend.skin_analyses
                        WHERE user_id = $1::uuid AND task_id = $2 AND deleted = FALSE
                        ORDER BY created_at DESC
                        LIMIT 1
                        """,
                        clean_uid,
                        clean_task,
                    )
                else:
                    row = await conn.fetchrow(
                        """
                        SELECT analysis_id, user_id, task_id, session_id, message_id,
                               overall_score, skin_type, summary, issues_json,
                               radar_dimensions_json, image_url, is_partial_face, payload_json, created_at
                        FROM backend.skin_analyses
                        WHERE user_id = $1::uuid AND deleted = FALSE
                        ORDER BY created_at DESC
                        LIMIT 1
                        """,
                        clean_uid,
                    )
            return self._row_to_profile(row)
        except Exception as exc:
            logger.warning("PG skin_analyses lookup failed: {}", exc)
            return None

    def _row_to_profile(self, row: Any) -> dict[str, Any] | None:
        if row is None:
            return None
        payload = parse_json_dict(row.get("payload_json"))
        issues = parse_json_list(row.get("issues_json"))
        radar = parse_json_list(row.get("radar_dimensions_json"))
        return {
            "profile_id": str(row.get("analysis_id") or ""),
            "tenant_key": str(row.get("user_id") or ""),
            "task_id": str(row.get("task_id") or ""),
            "overall_score": int(row.get("overall_score") or 0),
            "overall_state": str(row.get("summary") or ""),
            "skin_attribute_json": {"skinType": str(row.get("skin_type") or "")},
            "radar_dimensions_json": radar,
            "signals_json": issues,
            "image_url": str(row.get("image_url") or ""),
            "is_partial_face": bool(row.get("is_partial_face")),
            "payload_json": payload,
            "created_at": row.get("created_at"),
        }

    async def backdate_profile(
        self, profile_id: int | str, *, created_at: datetime
    ) -> None:
        del profile_id, created_at

    async def _fetch_profile(
        self,
        *,
        tenant_key: str,
        task_id: str | None = None,
        session_id: str | None = None,
        message_id: str | None = None,
    ) -> dict[str, Any] | None:
        tenant_key = str(tenant_key or "").strip()
        task_id = str(task_id or "").strip()
        session_id = str(session_id or "").strip()
        message_id = str(message_id or "").strip()
        if not tenant_key or not task_id or not session_id or not message_id:
            return None
        payload = await self._get_service_contents(
            task_id=task_id,
            user_id=tenant_key,
            session_id=session_id,
            message_id=message_id,
        )
        if payload is None:
            local = self._local_profiles.get(
                f"{tenant_key}:{task_id}"
            ) or self._local_profiles.get(task_id)
            if local is not None:
                if "profile_id" in local:
                    self._profile_tenants[str(local["profile_id"])] = tenant_key
                return local
            return None
        profile = self._map_service_response(payload, tenant_key=tenant_key)
        if profile is not None:
            self._profile_tenants[str(profile["profile_id"])] = tenant_key
        return profile

    async def _get_service_contents(
        self,
        *,
        task_id: str,
        user_id: str,
        session_id: str,
        message_id: str,
    ) -> dict[str, Any] | None:
        if not self.enabled:
            return None
        try:
            import httpx
        except ImportError:
            logger.warning(
                "SkinProcessor service query skipped: httpx is not installed"
            )
            return None
        try:
            from Mojing.infra.circuit_breaker import (
                CircuitBreaker,
                CircuitBreakerOpenException,
            )

            breaker = getattr(self, "_circuit_breaker", None)
            if breaker is None:
                breaker = CircuitBreaker(name="skin_processor")
                self._circuit_breaker = breaker

            client_kwargs: dict[str, Any] = {"timeout": self._timeout_s, "trust_env": False}
            if self._transport is not None:
                client_kwargs["transport"] = self._transport

            async def _fetch() -> dict[str, Any] | None:
                async with httpx.AsyncClient(**client_kwargs) as client:
                    response = await client.get(
                        f"{self._base_url}/skin-analysis/service-contents",
                        params={
                            "task_id": task_id,
                            "user_id": user_id,
                            "session_id": session_id,
                            "message_id": message_id,
                        },
                    )
                    if response.status_code == 404:
                        return None
                    response.raise_for_status()
                    return response.json()

            data = await breaker.call(_fetch)
            if data is None:
                return None
        except CircuitBreakerOpenException:
            logger.warning("SkinProcessor circuit open: task_id={}", task_id)
            return None
        except httpx.TimeoutException:
            logger.warning("SkinProcessor service query timed out: task_id={}", task_id)
            return None
        except httpx.HTTPError as exc:
            logger.warning(
                "SkinProcessor service query failed: task_id={} err={}", task_id, exc
            )
            return None
        except ValueError:
            logger.warning(
                "SkinProcessor service returned invalid JSON: task_id={}", task_id
            )
            return None
        return data if isinstance(data, dict) else None

    def _map_service_response(
        self, payload: dict[str, Any], *, tenant_key: str
    ) -> dict[str, Any] | None:
        service_task = self.parse_json_field(payload.get("service_task")) or {}
        contents = self.parse_json_field(payload.get("service_contents")) or []
        row = next(
            (
                item
                for item in contents
                if isinstance(item, dict)
                and str(item.get("content_type") or "") == "skin_analysis_result"
            ),
            None,
        )
        if not isinstance(row, dict):
            return None
        mapped = self._map_service_content_row(
            {
                **row,
                "service_task_row_id": service_task.get("id"),
                "external_task_id": service_task.get("task_id"),
                "input_params": service_task.get("input_params") or {},
                "trace_id": service_task.get("trace_id"),
                "status": service_task.get("status"),
                "stage": service_task.get("stage"),
            },
            tenant_key=tenant_key,
        )
        return mapped

    def _map_service_content_row(
        self, row: dict[str, Any], *, tenant_key: str
    ) -> dict[str, Any]:
        input_params = self.parse_json_field(row.get("input_params")) or {}
        object_refs = (
            self.parse_json_field(row.get("formatted_object_refs"))
            or self.parse_json_field(row.get("object_refs"))
            or []
        )
        content_json = (
            self.parse_json_field(row.get("formatted_content_json"))
            or self.parse_json_field(row.get("content_json"))
            or []
        )
        normalized_report = _find_object_ref_value(
            object_refs, "normalized_report"
        ) or _report_from_raw_payload(content_json)
        tab1 = (
            normalized_report.get("tab1_radar", {})
            if isinstance(normalized_report, dict)
            else {}
        )
        tab2 = (
            normalized_report.get("tab2_signals", {})
            if isinstance(normalized_report, dict)
            else {}
        )
        image_url = (
            _find_object_ref_field(object_refs, "source_image", "url")
            or input_params.get("image")
            or input_params.get("image_url")
            or ""
        )
        profile_id = str(
            row.get("profile_id") or row.get("id") or row.get("content_id") or ""
        )
        if not profile_id:
            profile_id = str(row.get("business_ref_id") or "")
        return {
            "profile_id": profile_id,
            "tenant_key": tenant_key,
            "session_key": input_params.get("normalized_session_id")
            or input_params.get("session_id")
            or input_params.get("session_key"),
            "message_id": input_params.get("message_id"),
            "image_url": image_url,
            "analysis_id": row.get("external_task_id") or input_params.get("task_id"),
            "skin_attribute_json": tab1.get("skinAttribute", {}),
            "overall_state": tab1.get("overallState", row.get("summary") or ""),
            "advantages_json": tab1.get("advantages", []),
            "signals_json": tab2.get("signals", []),
            "radar_dimensions_json": tab1.get("radarDimensions", []),
            "sync_status": "pending",
            "sync_reason": None,
            "synced_to_user_doc_at": None,
            "sync_error": None,
            "created_at": row.get("created_at"),
            "updated_at": row.get("updated_at"),
            "service_task_id": row.get("service_task_id"),
            "content_id": row.get("content_id"),
            "business_ref_type": "service_content",
            "business_ref_id": profile_id,
        }

    async def _update_profile_sync_status(
        self,
        profile_id: int | str,
        *,
        status: str,
        sync_reason: str | None = None,
        error: str | None = None,
    ) -> None:
        profile_id_text = str(profile_id or "").strip()
        if not profile_id_text:
            return
        tenant_key = self._profile_tenants.get(profile_id_text)
        if not tenant_key:
            return
        metadata = {
            "last_profile_id": profile_id_text,
            "sync_reason": sync_reason,
            "sync_error": error,
        }
        await self._block_meta_repo.upsert_block_meta(
            tenant_key=tenant_key,
            document_name=_SKIN_BLOCK_DOCUMENT_ID,
            block_name=_SKIN_BLOCK_KEY,
            block_type="skin_profile",
            source_ref_type="skin_analysis_result",
            source_ref_id=profile_id_text,
            sync_status=status,
            metadata=metadata,
        )

    parse_json_field = staticmethod(parse_json_safe)


def _find_object_ref_value(refs: Any, ref_type: str) -> dict[str, Any] | None:
    if not isinstance(refs, list):
        return None
    for item in refs:
        if (
            isinstance(item, dict)
            and item.get("type") == ref_type
            and isinstance(item.get("value"), dict)
        ):
            return item["value"]
    return None


def _find_object_ref_field(refs: Any, ref_type: str, field: str) -> str:
    if not isinstance(refs, list):
        return ""
    for item in refs:
        if isinstance(item, dict) and item.get("type") == ref_type and item.get(field):
            return str(item[field])
    return ""


def _report_from_raw_payload(content_json: Any) -> dict[str, Any]:
    """当标准化报告字段(''normalized_report'')缺失时执行的尽力兜底解析提取器。"""
    if not isinstance(content_json, list) or not content_json:
        return {}
    raw = content_json[0]
    if not isinstance(raw, dict):
        return {}
    overview = _coerce_json_object(raw.get("overview_json"))
    decode = _coerce_json_object(raw.get("decode_json"))
    secret = _coerce_json_object(raw.get("secret_json"))
    track = _coerce_json_object(raw.get("track_json"))
    return {
        "tab1_radar": {
            "skinAttribute": overview.get("skinAttribute", {}),
            "overallState": "",
            "advantages": [
                item.get("label")
                for item in track.get("talentTags", [])
                if isinstance(item, dict)
            ],
        },
        "tab2_signals": {"signals": decode.get("signals", [])},
        "tab3_focus": {"focusTags": secret.get("focusTags", [])},
    }


def _coerce_json_object(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if not isinstance(raw, str):
        return {}
    try:
        parsed = json.loads(raw or "{}")
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _task_payload(task: Any) -> dict[str, Any]:
    value = _task_value(task, "input_json")
    if not isinstance(value, dict):
        value = _task_value(task, "payload")
    return value if isinstance(value, dict) else {}


def _task_text(task: Any, key: str) -> str:
    return _text(_task_value(task, key))


def _task_value(task: Any, key: str) -> Any:
    if isinstance(task, dict):
        return task.get(key)
    return getattr(task, key, None)


def _text(value: Any) -> str:
    return str(value or "").strip()
