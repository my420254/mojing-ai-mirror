"""SkinDiaryResultRepository — nb_skin_diary_results 表的只读封装。

只读最新结果，用于在子 Agent 上下文构建时注入稳定分析数据。
写入由图像分析流水线（AnalyzeImageTool webhook 下游）负责，不在此处处理。
"""

from __future__ import annotations

import json
from typing import Any

from Mojing.storage.database import Database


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

    async def get_latest(self, tenant_key: str) -> dict[str, Any] | None:
        """返回该租户最近一条未删除的分析结果，无结果时返回 None。"""
        async with self._db.acquire() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    SELECT state, summary, chips, morning_steps, evening_steps, analyzed_at
                    FROM nb_skin_diary_results
                    WHERE tenant_key = %s AND deleted = 0
                    ORDER BY analyzed_at DESC
                    LIMIT 1
                    """,
                    (tenant_key,),
                )
                row = await cur.fetchone()

        if row is None:
            return None

        def _parse_json(v: Any) -> Any:
            if v is None:
                return None
            if isinstance(v, (list, dict)):
                return v
            try:
                return json.loads(v)
            except Exception:
                return None

        return {
            "state":         row[0],
            "summary":       row[1],
            "chips":         _parse_json(row[2]) or [],
            "morning_steps": _parse_json(row[3]) or [],
            "evening_steps": _parse_json(row[4]) or [],
            "analyzed_at":   str(row[5]) if row[5] else None,
        }
