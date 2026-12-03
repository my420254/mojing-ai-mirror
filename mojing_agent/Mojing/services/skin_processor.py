from __future__ import annotations

from datetime import datetime
from typing import Any

from loguru import logger

from Mojing.infra.json_utils import parse_json_safe
from Mojing.services._pg_helpers import is_uuid, parse_json_dict, parse_json_list
from Mojing.storage.document_block_meta_repo import DocumentBlockMetaRepository
from Mojing.storage.postgres_database import PostgresDatabase

_SKIN_BLOCK_DOCUMENT_ID = "USER.md"
_SKIN_BLOCK_KEY = "Learned Skin Profile"


class SkinProcessorProfileService:
    """肤质档案纯 PostgreSQL 单轨查询与同步服务。"""

    def __init__(self, db: PostgresDatabase) -> None:
        if db is None or not hasattr(db, "acquire"):
            raise RuntimeError("SkinProcessorProfileService requires a valid PostgresDatabase")
        self._db = db
        self._block_meta_repo = DocumentBlockMetaRepository(db)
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
        return self._db is not None

    async def find_pending(self, tenant_key: str) -> dict[str, Any] | None:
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
        del session_id, message_id
        meta = await self.get_block_meta(tenant_key, _SKIN_BLOCK_KEY)
        last_profile_id = str((meta or {}).get("last_profile_id") or "").strip() or None
        row = await self._pg_fetch_profile(tenant_key=tenant_key, task_id=task_id)
        if row is None:
            row = self._local_profiles.get(f"{tenant_key}:{task_id}") or self._local_profiles.get(task_id)
        if (
            row is not None
            and last_profile_id
            and str(row.get("profile_id") or "") == last_profile_id
        ):
            return None
        return row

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
        del since, image_id, image_ref, message_id, session_id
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
            async with self._db.acquire_readonly(tenant_key=clean_uid) as conn:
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
            async with self._db.acquire_readonly(tenant_key=clean_uid) as conn:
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
            profile = self._row_to_profile(row)
            if profile and profile.get("profile_id"):
                self._profile_tenants[str(profile["profile_id"])] = clean_uid
            return profile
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
