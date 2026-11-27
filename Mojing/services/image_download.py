from __future__ import annotations

from typing import Any
from urllib.parse import urlparse

from Mojing.api.request_link import current as current_request_link, format_traceparent
from Mojing.config import (
    make_backend_agent_projection_token,
    make_backend_service_base_url,
)


class ImageDownloadError(RuntimeError):
    pass


def needs_fresh_download_url(image_url: str) -> bool:

    parsed = urlparse(str(image_url or "").strip())
    if not parsed.scheme or not parsed.netloc:
        return False
    path = parsed.path or ""
    if "/media/assets/" in path or "/media/captures/" in path:
        return True
    host = (parsed.hostname or "").lower()
    return host.endswith(".volces.com") or host.endswith(".ivolces.com")


async def fresh_download_url(
    image_url: str = "",
    *,
    asset_id: str | None = None,
    object_key: str | None = None,
    user_id: str | None = None,
) -> str:

    base_url = make_backend_service_base_url()
    token = make_backend_agent_projection_token()
    if not base_url or not token:
        raise ImageDownloadError("Backend image refresh is not configured")

    try:
        import httpx
    except ImportError as exc:
        raise ImageDownloadError(
            "httpx is required to refresh photo download URLs"
        ) from exc

    body: dict[str, Any] = {}
    if str(image_url or "").strip():
        body["url"] = str(image_url).strip()
    if str(asset_id or "").strip():
        body["asset_id"] = str(asset_id).strip()
    if str(object_key or "").strip():
        body["object_key"] = str(object_key).strip().lstrip("/")
    if str(user_id or "").strip():
        body["user_id"] = str(user_id).strip()
    if not body:
        raise ImageDownloadError("No media identifier provided for refresh")

    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }
    link = current_request_link()
    trace_id = str(link.trace_id or "").strip() if link is not None else ""
    if trace_id:
        headers["X-Trace-Id"] = trace_id
        tp = format_traceparent(trace_id)
        if tp:
            headers["traceparent"] = tp

    try:
        async with httpx.AsyncClient(timeout=5.0, trust_env=False) as client:
            response = await client.post(
                f"{base_url}/internal/agent/media-download-url",
                headers=headers,
                json=body,
            )
            response.raise_for_status()
            payload = response.json()
    except Exception as exc:
        raise ImageDownloadError(f"Backend image refresh failed: {exc}") from exc

    data = payload.get("data") if isinstance(payload, dict) else None
    download_url = ""
    if isinstance(data, dict):
        download_url = str(data.get("download_url") or "").strip()
    if not download_url:
        raise ImageDownloadError("Backend image refresh returned no download URL")
    return download_url
