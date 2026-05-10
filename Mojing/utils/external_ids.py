"""Helpers for IDs sent to external Mojing services."""

from __future__ import annotations

import hashlib

EXTERNAL_ID_MAX_LEN = 64


def fit_external_id(value: str, *, max_len: int = EXTERNAL_ID_MAX_LEN) -> str:
    """Return a stable ID that fits external service length limits."""

    raw = str(value or "").strip()
    if len(raw) <= max_len:
        return raw
    digest = hashlib.blake2b(raw.encode("utf-8"), digest_size=6).hexdigest()
    head_len = max(1, max_len - len(digest) - 1)
    return f"{raw[:head_len]}-{digest}"
