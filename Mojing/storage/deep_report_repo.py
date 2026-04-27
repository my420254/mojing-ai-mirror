"""Read-only repository for deep analysis report tables."""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from Mojing.storage.database import Database


class DeepReportRepository:
    """只读封装：JOIN nb_deep_analysis_reports + nb_agent_field_reports。"""

    def __init__(self, db: Database) -> None:
        self._db = db

    async def find_latest(self, tenant_key: str) -> dict[str, Any] | None:
        """返回该用户最新一份完成态报告。"""
        return await self._fetch_one(
            """
            WHERE a.user_id=%s AND a.status='done' AND a.deleted=0
            ORDER BY a.create_time DESC
            LIMIT 1
            """,
            (tenant_key,),
        )

    async def has_done_since(
        self,
        *,
        tenant_key: str,
        since: str | datetime,
        trace_id: str | None = None,
        report_id: str | None = None,
    ) -> bool:
        """验证异步报告是否已经真正落库完成。

        优先用 report_id / trace_id 精确匹配；没有精确标识时退化为
        tenant + create_time >= task.created_at 的时间窗判断。
        """
        clauses = ["a.user_id=%s", "a.status='done'", "a.deleted=0"]
        params: list[Any] = [tenant_key]
        if report_id:
            clauses.append("a.report_id=%s")
            params.append(report_id)
        elif trace_id:
            clauses.append("a.trace_id=%s")
            params.append(trace_id)
        else:
            clauses.append("a.create_time >= %s")
            params.append(since)

        sql = f"""
            SELECT 1
            FROM nb_deep_analysis_reports a
            WHERE {' AND '.join(clauses)}
            LIMIT 1
        """
        async with self._db.acquire() as conn:
            async with conn.cursor() as cur:
                await cur.execute(sql, tuple(params))
                row = await cur.fetchone()
        return row is not None

    async def find_error_since(
        self,
        *,
        tenant_key: str,
        since: str | datetime,
        trace_id: str | None = None,
        report_id: str | None = None,
    ) -> dict[str, Any] | None:
        """查找异步报告是否已写入 error 状态。"""
        clauses = ["a.user_id=%s", "a.status='error'", "a.deleted=0"]
        params: list[Any] = [tenant_key]
        if report_id:
            clauses.append("a.report_id=%s")
            params.append(report_id)
        elif trace_id:
            clauses.append("a.trace_id=%s")
            params.append(trace_id)
        else:
            clauses.append("a.create_time >= %s")
            params.append(since)

        return await self._fetch_one(
            f"WHERE {' AND '.join(clauses)} ORDER BY a.create_time DESC LIMIT 1",
            tuple(params),
        )

    async def _fetch_one(self, where_sql: str, params: tuple[Any, ...]) -> dict[str, Any] | None:
        async with self._db.acquire() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    f"""
                    SELECT
                        a.report_id, a.user_id, a.session_id, a.status,
                        a.strategy_version, a.trace_id,
                        a.overview_json AS analysis_overview,
                        a.decode_json AS analysis_decode,
                        a.secret_json AS analysis_secret,
                        a.track_json AS analysis_track,
                        a.create_time, a.update_time,
                        f.overview_json AS field_overview,
                        f.decode_json AS field_decode,
                        f.secret_json AS field_secret,
                        f.track_json AS field_track
                    FROM nb_deep_analysis_reports a
                    LEFT JOIN nb_agent_field_reports f
                      ON f.report_id = a.report_id AND f.deleted = 0
                    {where_sql}
                    """,
                    params,
                )
                row = await cur.fetchone()
                cols = [d[0] for d in cur.description] if cur.description else []
        if row is None:
            return None
        item = dict(zip(cols, row))
        for key in ("analysis_overview", "analysis_decode", "analysis_secret", "analysis_track",
                    "field_overview", "field_decode", "field_secret", "field_track"):
            item[key] = self.parse_json_field(item.get(key))
        for key in ("create_time", "update_time"):
            value = item.get(key)
            if isinstance(value, datetime):
                item[key] = value.strftime("%Y-%m-%d %H:%M:%S")
        return item

    @staticmethod
    def parse_json_field(raw: Any) -> Any:
        if raw is None or isinstance(raw, (dict, list)):
            return raw
        try:
            return json.loads(raw)
        except (TypeError, json.JSONDecodeError):
            return raw
