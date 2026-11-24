"""将持久化照片存储地址刷新为可直连下载的临时签名 URL。

历史对话回合中保存的是上传时的原始媒体引用，它可能是 Go Backend 的稳定媒体路径，
也可能是已过期的对象存储(TOS)预签名链接；多模态视觉模型在当前请求必须拿到有效期内
的可直连对象存储签名下载链接。
"""

from __future__ import annotations

from urllib.parse import urlparse

from Mojing.config import (
    make_backend_agent_projection_token,
    make_backend_service_base_url,
)


class ImageDownloadError(RuntimeError):
    """当存储的旧照片引用无法置换为有效的可下载直链时抛出的显式异常。"""


def needs_fresh_download_url(image_url: str) -> bool:
    """判断当前存储的照片引用在提交给大模型前是否需要向后端重新申请直链签名。"""

    parsed = urlparse(str(image_url or "").strip())
    if not parsed.scheme or not parsed.netloc:
        return False
    path = parsed.path or ""
    if "/media/assets/" in path or "/media/captures/" in path:
        return True
    host = (parsed.hostname or "").lower()
    return host.endswith(".volces.com") or host.endswith(".ivolces.com")


async def fresh_download_url(image_url: str) -> str:
    """调用 Go Backend 媒体签名接口，为已存储的照片引用签发有时效限制的直连下载 URL。"""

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
        raise ImageDownloadError(f"Backend image refresh failed: {exc}") from exc

    data = payload.get("data") if isinstance(payload, dict) else None
    download_url = ""
    if isinstance(data, dict):
        download_url = str(data.get("download_url") or "").strip()
    if not download_url:
        raise ImageDownloadError("Backend image refresh returned no download URL")
    return download_url
