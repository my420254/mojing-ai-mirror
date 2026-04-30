"""SkinDiaryResultRepository — nb_skin_diary_results 表的只读封装。

只读最新结果，用于在子 Agent 上下文构建时注入稳定分析数据。
写入由图像分析流水线（AnalyzeImageTool webhook 下游）负责，不在此处处理。
"""

from __future__ import annotations

import json
from datetime import date
from typing import Any

from Mojing.storage.database import Database
from Mojing.utils.skin_diary_time import (
    infer_skin_diary_metadata_from_create_time,
    skin_diary_business_day_range,
    skin_diary_slot_range,
    strip_tz,
)


def _parse_json(v: Any) -> Any:
    if v is None:
        return None
    if isinstance(v, (list, dict)):
        return v
    try:
        return json.loads(v)
    except Exception:
        return None


def _format_row(row: Any) -> dict[str, Any]:
    create_time = row[6]
    inferred = infer_skin_diary_metadata_from_create_time(create_time or row[5])
    return {
        "state":         row[0],
        "summary":       row[1],
        "chips":         _parse_json(row[2]) or [],
        "morning_steps": _parse_json(row[3]) or [],
        "evening_steps": _parse_json(row[4]) or [],
        "analyzed_at":   str(row[5]) if row[5] else None,
        "create_time":   str(create_time) if create_time else None,
        "diary_date":    inferred.business_date.isoformat() if inferred.business_date else None,
        "diary_slot":    inferred.diary_slot or "",
        "generation_reason": inferred.generation_reason or "",
    }


class SkinDiaryResultRepository:
    """从 nb_skin_diary_results 读取皮肤日记分析结果。"""

    def __init__(self, db: Database) -> None:
        self._db = db

    async def has_today_result(self, tenant_key: str) -> bool:
        """返回该租户今天是否已有未删除的肌肤日记结果。"""
        async with self._db.acquire() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    SELECT 1
                    FROM nb_skin_diary_results
                    WHERE tenant_key = %s
                      AND deleted = 0
                      AND DATE(analyzed_at) = CURRENT_DATE()
                    LIMIT 1
                    """,
                    (tenant_key,),
                )
                row = await cur.fetchone()
        return row is not None

    async def has_result_for_business_date(
        self,
        tenant_key: str,
        business_date: date,
    ) -> bool:
        """返回该租户在指定业务日期是否已有任意未删除的肌肤日记。"""
        bounds = skin_diary_business_day_range(business_date)
        async with self._db.acquire() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    SELECT 1
                    FROM nb_skin_diary_results
                    WHERE tenant_key = %s
                      AND deleted = 0
                      AND COALESCE(create_time, analyzed_at) >= %s
                      AND COALESCE(create_time, analyzed_at) < %s
                    LIMIT 1
                    """,
                    (tenant_key, strip_tz(bounds.start), strip_tz(bounds.end)),
                )
                row = await cur.fetchone()
        return row is not None

    async def has_result_for_business_date_slot(
        self,
        tenant_key: str,
        business_date: date,
        diary_slot: str,
    ) -> bool:
        """返回该业务日期 + slot 是否已有未删除的肌肤日记。"""
        bounds = skin_diary_slot_range(business_date, diary_slot)
        async with self._db.acquire() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    SELECT 1
                    FROM nb_skin_diary_results
                    WHERE tenant_key = %s
                      AND deleted = 0
                      AND COALESCE(create_time, analyzed_at) >= %s
                      AND COALESCE(create_time, analyzed_at) < %s
                    LIMIT 1
                    """,
                    (tenant_key, strip_tz(bounds.start), strip_tz(bounds.end)),
                )
                row = await cur.fetchone()
        return row is not None

    async def get_latest(self, tenant_key: str) -> dict[str, Any] | None:
        """返回该租户最近一条未删除的分析结果，无结果时返回 None。"""
        async with self._db.acquire() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    SELECT state, summary, chips, morning_steps, evening_steps, analyzed_at, create_time
                    FROM nb_skin_diary_results
                    WHERE tenant_key = %s AND deleted = 0
                    ORDER BY COALESCE(create_time, analyzed_at) DESC
                    LIMIT 1
                    """,
                    (tenant_key,),
                )
                row = await cur.fetchone()

        if row is None:
            return None
        return _format_row(row)

    async def get_results_for_business_date(
        self,
        tenant_key: str,
        business_date: date,
        *,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        """返回指定业务日期下保留的肌肤日记，按生成时间倒序。"""
        bounds = skin_diary_business_day_range(business_date)
        async with self._db.acquire() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    SELECT state, summary, chips, morning_steps, evening_steps, analyzed_at, create_time
                    FROM nb_skin_diary_results
                    WHERE tenant_key = %s
                      AND deleted = 0
                      AND COALESCE(create_time, analyzed_at) >= %s
                      AND COALESCE(create_time, analyzed_at) < %s
                    ORDER BY COALESCE(create_time, analyzed_at) DESC
                    LIMIT %s
                    """,
                    (
                        tenant_key,
                        strip_tz(bounds.start),
                        strip_tz(bounds.end),
                        max(1, min(int(limit), 100)),
                    ),
                )
                rows = await cur.fetchall()
        return [_format_row(row) for row in rows]
