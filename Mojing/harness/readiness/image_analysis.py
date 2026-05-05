"""Readiness/status view for image analysis jobs."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from Mojing.harness.readiness.base import parse_time, stringify_time

if TYPE_CHECKING:
    from Mojing.storage.document_repo import DocumentRepository
    from Mojing.storage.image_repo import ImageRepository


_LEARNED_SKIN_PROFILE_HEADING = "## Learned Skin Profile"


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
        timezone_name: str = "Asia/Shanghai",
    ) -> None:
        self._image_repo = image_repo
        self._document_repo = document_repo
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

        phase = str(latest_job.get("status") or "stored").strip().lower() or "stored"
        created_at = latest_job.get("created_at")
        fresh = self._is_today(created_at)
        facts = {
            "tenant_key": tenant_key,
            "phase": phase,
            "latest_image_job_id": latest_job.get("job_id"),
            "latest_image_status": phase,
            "latest_image_at": stringify_time(created_at),
            "latest_image_updated_at": stringify_time(latest_job.get("updated_at")),
            "latest_image_last_error": latest_job.get("last_error"),
            "has_fresh_image_today": fresh,
            "has_learned_skin_profile": has_lsp,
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
