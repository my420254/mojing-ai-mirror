"""Refresh a stored photo address into a direct download URL.

Historical turns keep whatever address was saved at upload time. That address
may be HotGo's stable media path or an expired TOS signature. The vision model
needs a direct object-storage URL signed for this request.
"""

from __future__ import annotations

from urllib.parse import urlparse

from Mojing.config import make_hotgo_agent_projection_token, make_hotgo_service_base_url


class ImageDownloadError(RuntimeError):
    """A stored photo address could not be turned into a downloadable URL."""


def needs_fresh_download_url(image_url: str) -> bool:
    """Return whether this stored address must be re-signed before model use."""

    parsed = urlparse(str(image_url or "").strip())
    if not parsed.scheme or not parsed.netloc:
        return False
    path = parsed.path or ""
    if "/media/assets/" in path or "/media/captures/" in path:
        return True
    host = (parsed.hostname or "").lower()
    return host.endswith(".volces.com") or host.endswith(".ivolces.com")


async def fresh_download_url(image_url: str) -> str:
    """Ask HotGo to sign a direct download URL for a stored photo address."""

    base_url = make_hotgo_service_base_url()
    token = make_hotgo_agent_projection_token()
    if not base_url or not token:
        raise ImageDownloadError("HotGo image refresh is not configured")

    try:
        import httpx
    except ImportError as exc:
        raise ImageDownloadError("httpx is required to refresh photo download URLs") from exc

    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            response = await client.post(
                f"{base_url}/internal/agent/media-download-url",
                headers={
                    "Authorization": f"Bearer {token}",
                    "Content-Type": "application/json",
                },
                json={"url": image_url},
            )
            response.raise_for_status()
            payload = response.json()
    except Exception as exc:
        raise ImageDownloadError(f"HotGo image refresh failed: {exc}") from exc

    data = payload.get("data") if isinstance(payload, dict) else None
    download_url = ""
    if isinstance(data, dict):
        download_url = str(data.get("download_url") or "").strip()
    if not download_url:
        raise ImageDownloadError("HotGo image refresh returned no download URL")
    return download_url
