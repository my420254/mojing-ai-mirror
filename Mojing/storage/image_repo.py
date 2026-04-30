"""ImageRepository — 存储并检索租户上传的图片引用。

nb_image_analysis_jobs 表用于持久化每次上传的图片 URL，
ContextBuilder 通过 get_latest() 在后续对话轮次中复用最近一张图片，
使主 Agent 在用户没有重新上传图片时也能"看到"皮肤照片。

表关键字段（NOT NULL）：
  job_id (PK), tenant_key, session_key, image_id, image_ref,
  focus, status, created_at
"""

from __future__ import annotations

import hashlib
import uuid

from Mojing.storage.database import Database


class ImageRepository:
    """对 nb_image_analysis_jobs 的轻量读写封装层。"""

    def __init__(self, db: Database) -> None:
        self._db = db

    async def store(
        self,
        tenant_key: str,
        session_key: str,
        image_ref: str,
    ) -> None:
        """存储一条图片记录（每次上传时调用）。"""
        from datetime import datetime
        now = datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")
        job_id   = uuid.uuid4().hex
        image_id = hashlib.md5(image_ref.encode("utf-8")).hexdigest()

        async with self._db.acquire() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    INSERT INTO nb_image_analysis_jobs
                        (job_id, tenant_key, session_key, image_id, image_ref,
                         focus, status, created_at, updated_at)
                    VALUES (%s, %s, %s, %s, %s, 'image_full', 'stored', %s, %s)
                    """,
                    (job_id, tenant_key, session_key, image_id, image_ref, now, now),
                )

    async def get_latest(self, tenant_key: str) -> str | None:
        """返回该租户最近一次上传的图片 URL，若无则返回 None。"""
        async with self._db.acquire() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    SELECT image_ref
                    FROM nb_image_analysis_jobs
                    WHERE tenant_key = %s
                    ORDER BY created_at DESC
                    LIMIT 1
                    """,
                    (tenant_key,),
                )
                row = await cur.fetchone()
        return row[0] if row else None

    async def get_latest_excluding(self, tenant_key: str, exclude_refs: list[str] | None = None) -> str | None:
        """返回排除指定图片后的最近上传图片 URL，用于重拍时取原图。"""
        excluded = [str(ref) for ref in (exclude_refs or []) if str(ref or "").strip()]
        if not excluded:
            return await self.get_latest(tenant_key)

        placeholders = ", ".join(["%s"] * len(excluded))
        async with self._db.acquire() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    f"""
                    SELECT image_ref
                    FROM nb_image_analysis_jobs
                    WHERE tenant_key = %s
                      AND image_ref NOT IN ({placeholders})
                    ORDER BY created_at DESC
                    LIMIT 1
                    """,
                    (tenant_key, *excluded),
                )
                row = await cur.fetchone()
        return row[0] if row else None

    async def get_latest_time(self, tenant_key: str) -> "datetime | None":
        """返回该租户最近一次上传图片的时间（UTC），若无则返回 None。"""
        from datetime import datetime
        async with self._db.acquire() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    SELECT created_at
                    FROM nb_image_analysis_jobs
                    WHERE tenant_key = %s
                    ORDER BY created_at DESC
                    LIMIT 1
                    """,
                    (tenant_key,),
                )
                row = await cur.fetchone()
        if row is None:
            return None
        val = row[0]
        if hasattr(val, "year"):   # datetime 对象
            return val
        return datetime.strptime(str(val), "%Y-%m-%d %H:%M:%S")
