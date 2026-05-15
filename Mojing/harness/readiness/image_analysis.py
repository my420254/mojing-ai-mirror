"""Readiness/status view for image analysis jobs."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from Mojing.harness.readiness.base import normalize_status, parse_time, stringify_time

if TYPE_CHECKING:
    from Mojing.storage.document_repo import DocumentRepository
    from Mojing.storage.image_repo import ImageRepository
    from Mojing.storage.skin_profile_repo import SkinProfileRepository


_LEARNED_SKIN_PROFILE_HEADING = "## Learned Skin Profile"
_RAW_ACTIVE_STATUSES = {"queued", "running", "wait_external"}


def normalize_image_analysis_phase(status: Any) -> str:
    """Map image job DB statuses to canonical business phases.

    RuntimeTask owns queued/running/wait_external/succeeded/failed. The image job
    table still records finer business milestones; expose those as semantic
    phases instead of leaking raw table statuses into gate/status logic.
    """
    raw = normalize_status(status)
    if raw in {"", "unknown"}:
        return "asset_available"
    if raw in {"uploaded", "stored"}:
        return "asset_available"
    if raw in _RAW_ACTIVE_STATUSES:
        return raw
    if raw in {"profile_available", "succeeded"}:
        return "profile_sync_pending"
    if raw == "user_md_synced":
        return "ready"
    if raw == "failed":
        return "failed"
    return raw


@dataclass(slots=True)
class ImageAnalysisStatus:
    phase: str
    latest_job: dict[str, Any] | None = None
    has_image: bool = False
    has_fresh_image_today: bool = False
    has_learned_skin_profile: bool = False
    facts: dict[str, Any] = field(default_factory=dict)


class ImageAnalysisReadiness:
    """Reads the latest image analysis business state for a tenant."""

    def __init__(
        self,
        *,
        image_repo: "ImageRepository | None" = None,
        document_repo: "DocumentRepository | None" = None,
        skin_profile_repo: "SkinProfileRepository | None" = None,
        timezone_name: str = "Asia/Shanghai",
    ) -> None:
        self._image_repo = image_repo
        self._document_repo = document_repo
        self._skin_profile_repo = skin_profile_repo
        self._tz = ZoneInfo(timezone_name)

    async def get_latest_status(self, tenant_key: str) -> ImageAnalysisStatus:
        tenant_key = str(tenant_key or "").strip()
        latest_job = await self._latest_job(tenant_key)
        user_md = await self._user_md(tenant_key)
        has_lsp = _has_learned_skin_profile(user_md)

        if latest_job is None:
            return ImageAnalysisStatus(
                phase="no_photo",
                latest_job=None,
                has_image=False,
                has_fresh_image_today=False,
                has_learned_skin_profile=has_lsp,
                facts={
                    "tenant_key": tenant_key,
                    "phase": "no_photo",
                    "has_learned_skin_profile": has_lsp,
                },
            )

        raw_status = normalize_status(latest_job.get("status") or "stored") or "stored"
        phase = normalize_image_analysis_phase(raw_status)
        latest_profile = await self._latest_profile(tenant_key)
        profile_sync_status = normalize_status((latest_profile or {}).get("sync_status"))
        if phase in {"profile_sync_pending", "ready"}:
            phase = _phase_from_profile_sync_status(
                profile_sync_status,
                fallback=phase,
                has_profile=latest_profile is not None,
            )
        created_at = latest_job.get("created_at")
        fresh = self._is_today(created_at)
        facts = {
            "tenant_key": tenant_key,
            "phase": phase,
            "latest_image_job_id": latest_job.get("job_id"),
            "latest_image_status": phase,
            "latest_image_status_raw": raw_status,
            "latest_image_at": stringify_time(created_at),
            "latest_image_updated_at": stringify_time(latest_job.get("updated_at")),
            "latest_image_last_error": latest_job.get("last_error"),
            "has_fresh_image_today": fresh,
            "has_learned_skin_profile": has_lsp,
            "latest_profile_id": (latest_profile or {}).get("profile_id"),
            "latest_profile_sync_status": profile_sync_status,
            "latest_profile_synced_to_user_doc_at": stringify_time(
                (latest_profile or {}).get("synced_to_user_doc_at")
            ),
            "latest_profile_created_at": stringify_time((latest_profile or {}).get("created_at")),
            "latest_profile_sync_error": (latest_profile or {}).get("sync_error"),
        }
        return ImageAnalysisStatus(
            phase=phase,
            latest_job=latest_job,
            has_image=True,
            has_fresh_image_today=fresh,
            has_learned_skin_profile=has_lsp,
            facts=facts,
        )

    async def _latest_job(self, tenant_key: str) -> dict[str, Any] | None:
        if self._image_repo is None or not hasattr(self._image_repo, "find_latest_job"):
            return None
        return await self._image_repo.find_latest_job(tenant_key)

    async def _user_md(self, tenant_key: str) -> str:
        if self._document_repo is None:
            return ""
        return await self._document_repo.get(tenant_key, "USER.md") or ""

    async def _latest_profile(self, tenant_key: str) -> dict[str, Any] | None:
        if self._skin_profile_repo is None or not hasattr(self._skin_profile_repo, "get_latest"):
            return None
        return await self._skin_profile_repo.get_latest(tenant_key)

    def _is_today(self, value: Any) -> bool:
        dt = parse_time(value)
        if dt is None:
            return False
        return dt.astimezone(self._tz).date() == datetime.now(self._tz).date()


def _has_learned_skin_profile(content: str) -> bool:
    text = str(content or "")
    idx = text.find(_LEARNED_SKIN_PROFILE_HEADING)
    if idx < 0:
        return False
    body = text[idx + len(_LEARNED_SKIN_PROFILE_HEADING):]
    next_heading = body.find("\n## ")
    if next_heading >= 0:
        body = body[:next_heading]
    return bool(body.strip())


def _phase_from_profile_sync_status(
    sync_status: str,
    *,
    fallback: str,
    has_profile: bool,
) -> str:
    if sync_status in {"synced", "skipped"}:
        return "ready"
    if sync_status == "failed":
        return "profile_sync_failed"
    if has_profile or fallback == "profile_sync_pending":
        return "profile_sync_pending"
    return fallback
