"""TopicRepository — 读写 nb_topic_tracking 表。

nb_topic_tracking 存储每个租户的短期会话状态：
  - topics：聊点状态机（discussing / pending / resolved）
  - mood：当前情绪档（high / neutral / low）
  - total_turns：累计轮次，供 hook 判断粘性衰减

复用 nanobot 已有表结构，不做任何 Schema 变更。
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from Mojing.storage.database import Database


class TopicRepository:
    """从 MySQL 读写租户的聊点追踪状态。"""

    def __init__(self, db: Database) -> None:
        self._db = db

    async def get(self, tenant_key: str) -> dict[str, Any] | None:
        """返回该租户当前的追踪状态，不存在则返回 None。"""
        async with self._db.acquire() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    SELECT topics, mood, total_turns, last_reminder_turn,
                           last_memory_extract_turn
                    FROM nb_topic_tracking
                    WHERE tenant_key = %s
                    LIMIT 1
                    """,
                    (tenant_key,),
                )
                row = await cur.fetchone()

        if row is None:
            return None

        topics_raw, mood_raw, total_turns, last_reminder, last_extract = row
        return {
            "topics":                   _decode_json(topics_raw) or {},
            "mood":                     _decode_json(mood_raw),
            "total_turns":              int(total_turns or 0),
            "last_reminder_turn":       int(last_reminder or 0),
            "last_memory_extract_turn": int(last_extract or 0),
        }

    async def upsert(
        self,
        tenant_key: str,
        topics: dict[str, Any],
        total_turns: int,
        last_reminder_turn: int,
        last_memory_extract_turn: int = 0,
        mood: dict[str, Any] | None = None,
    ) -> None:
        """插入或更新租户的追踪状态。"""
        now = datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")
        async with self._db.acquire() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    INSERT INTO nb_topic_tracking
                        (tenant_key, topics, mood, total_turns, last_reminder_turn,
                         last_memory_extract_turn, updated_at)
                    VALUES (%s, %s, %s, %s, %s, %s, %s)
                    ON DUPLICATE KEY UPDATE
                        topics                   = VALUES(topics),
                        mood                     = VALUES(mood),
                        total_turns              = VALUES(total_turns),
                        last_reminder_turn       = VALUES(last_reminder_turn),
                        last_memory_extract_turn = VALUES(last_memory_extract_turn),
                        updated_at               = VALUES(updated_at)
                    """,
                    (
                        tenant_key,
                        json.dumps(topics, ensure_ascii=False),
                        json.dumps(mood, ensure_ascii=False) if mood else None,
                        total_turns,
                        last_reminder_turn,
                        last_memory_extract_turn,
                        now,
                    ),
                )


# ---------------------------------------------------------------------------
# 辅助函数
# ---------------------------------------------------------------------------

def _decode_json(value: Any) -> Any:
    if isinstance(value, (bytes, bytearray)):
        value = value.decode("utf-8", errors="replace")
    if isinstance(value, str):
        try:
            return json.loads(value)
        except Exception:
            return None
    return value
