"""把真实租户在某个消息截点之前的状态克隆到新的测试租户。

典型用法（在项目根目录运行）：

    python -m script.clone_tenant_snapshot \\
        --src-tenant 395 \\
        --src-session "main:session_395_1780476981576_T3X2ls" \\
        --dst-tenant "test_395_before_sunscreen_20260610" \\
        --msg-seq-cutoff 58

复制范围：
  - nb_sessions             会话行（last_consolidated 按截点调整）
  - nb_session_messages     seq <= cutoff 的历史消息
  - nb_tenant_documents     快照时间前的最新文档版本（USER.md / SOUL.md 等）
  - nb_memory_entries       通过 memory ledger 还原快照时间点的 memory
  - nb_tenant_skin_profiles 快照时间前最新 N 条皮肤画像（默认 3）
  - nb_skin_diary_results   快照时间前最新 N 条肌肤日记结果（默认 2）
  - nb_skincare_cabinet_product  快照时间前已创建的未删除护肤柜产品
  - nb_slow_model_reports   快照时间前最新 done 深度报告（默认 1）
  - nb_image_analysis_jobs  快照时间前最新 N 条图片分析记录（默认 3）
  - nb_tenant_state         journey/stage 状态

不复制：
  - nb_runtime_tasks / nb_cron_jobs（不想带入挂起任务）
  - nb_memory_ledgers（dream 状态从 0 开始）
  - nb_subagent_runs / nb_dream_artifacts
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv
load_dotenv(ROOT / ".env")

from Mojing.config import make_agent_postgres_kwargs as make_db_kwargs
from Mojing.storage.database import Database


# ─────────────────────────────────────────────────────────────────────────────
# 工具函数
# ─────────────────────────────────────────────────────────────────────────────

def _now() -> str:
    return datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")


def _as_dt_text(value: Any) -> str:
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M:%S")
    return str(value or "").strip()


async def resolve_snapshot_at(
    db: Database,
    *,
    src_tenant: str,
    src_session: str,
    msg_seq_cutoff: int,
    explicit: str,
) -> str:
    """默认用 cutoff 消息的 created_at 作为业务快照时间。"""
    if explicit:
        return explicit
    async with db.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                """
                SELECT created_at
                FROM nb_session_messages
                WHERE tenant_key=%s AND session_key=%s AND seq<=%s
                ORDER BY seq DESC
                LIMIT 1
                """,
                (src_tenant, src_session, msg_seq_cutoff),
            )
            row = await cur.fetchone()
    if not row:
        raise ValueError(
            f"cannot resolve snapshot time for {src_tenant}/{src_session} "
            f"seq<={msg_seq_cutoff}"
        )
    return _as_dt_text(row[0])


def _replace_keys(value: Any, src_tenant: str, dst_tenant: str) -> Any:
    """递归替换字符串中的 tenant_key / user_id / session_key 前缀。"""
    if isinstance(value, str):
        return value.replace(src_tenant, dst_tenant)
    if isinstance(value, dict):
        return {k: _replace_keys(v, src_tenant, dst_tenant) for k, v in value.items()}
    if isinstance(value, list):
        return [_replace_keys(v, src_tenant, dst_tenant) for v in value]
    return value


def _replace_session_key(sk: str | None, src_session: str, dst_session: str) -> str | None:
    if sk is None:
        return None
    return sk.replace(src_session, dst_session) if src_session in sk else sk


# ─────────────────────────────────────────────────────────────────────────────
# 各表复制逻辑
# ─────────────────────────────────────────────────────────────────────────────

async def clone_sessions(
    db: Database,
    *,
    src_tenant: str,
    src_session: str,
    dst_tenant: str,
    dst_session: str,
    msg_seq_cutoff: int,
) -> int:
    """复制 nb_sessions，last_consolidated 按截点收敛。"""
    async with db.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                """
                SELECT tenant_key, session_key, session_type, origin_session_key,
                       channel, chat_id, title, is_primary, last_consolidated,
                       metadata_json, created_at
                FROM nb_sessions
                WHERE tenant_key=%s AND session_key=%s
                LIMIT 1
                """,
                (src_tenant, src_session),
            )
            row = await cur.fetchone()

    if not row:
        print(f"  [WARN] nb_sessions: src not found ({src_tenant} / {src_session}), skipping.")
        return 0

    (_, _, session_type, origin_sk, channel, chat_id, title,
     is_primary, last_consolidated, metadata_json, created_at) = row

    # last_consolidated 不能超过截点（否则全部消息都落在压缩区外）
    safe_lc = min(int(last_consolidated or 0), msg_seq_cutoff - 1)
    safe_lc = max(safe_lc, 0)
    now = _now()

    async with db.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                """
                INSERT INTO nb_sessions
                    (tenant_key, session_key, session_type, origin_session_key,
                     channel, chat_id, title, is_primary, last_consolidated,
                     metadata_json, created_at, updated_at)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                ON DUPLICATE KEY UPDATE updated_at=VALUES(updated_at)
                """,
                (
                    dst_tenant, dst_session, session_type,
                    _replace_session_key(origin_sk, src_session, dst_session),
                    channel, chat_id, title, 0,
                    safe_lc,
                    metadata_json,
                    str(created_at) if created_at else now,
                    now,
                ),
            )
    print(f"  nb_sessions:              1 row  (last_consolidated {last_consolidated} → {safe_lc})")
    return 1


async def clone_session_messages(
    db: Database,
    *,
    src_tenant: str,
    src_session: str,
    dst_tenant: str,
    dst_session: str,
    msg_seq_cutoff: int,
) -> int:
    """复制 nb_session_messages，仅保留 seq <= cutoff。"""
    async with db.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                """
                SELECT seq, content_json, message_json, role, tool_name,
                       tool_call_id, tokens_estimate, created_at
                FROM nb_session_messages
                WHERE tenant_key=%s AND session_key=%s AND seq<=%s
                ORDER BY seq ASC
                """,
                (src_tenant, src_session, msg_seq_cutoff),
            )
            rows = await cur.fetchall()

    if not rows:
        print(f"  nb_session_messages:      0 rows (nothing before seq {msg_seq_cutoff})")
        return 0

    now = _now()
    inserted = 0
    async with db.acquire() as conn:
        async with conn.cursor() as cur:
            for row in rows:
                (seq, content_json, message_json, role,
                 tool_name, tool_call_id, tokens_estimate, created_at) = row

                # message_json 里的 session_key / tenant_key 引用也替换掉
                msg_raw = message_json
                if isinstance(msg_raw, str):
                    msg_raw = msg_raw.replace(src_tenant, dst_tenant).replace(src_session, dst_session)
                elif isinstance(msg_raw, dict):
                    msg_raw = json.dumps(
                        _replace_keys(msg_raw, src_tenant, dst_tenant),
                        ensure_ascii=False,
                    )

                content_raw = content_json
                if isinstance(content_raw, str):
                    content_raw = content_raw.replace(src_tenant, dst_tenant)
                elif isinstance(content_raw, (dict, list)):
                    content_raw = json.dumps(
                        _replace_keys(content_raw, src_tenant, dst_tenant),
                        ensure_ascii=False,
                    )

                await cur.execute(
                    """
                    INSERT IGNORE INTO nb_session_messages
                        (tenant_key, session_key, seq, content_json, message_json,
                         role, tool_name, tool_call_id, tokens_estimate, created_at)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                    """,
                    (
                        dst_tenant, dst_session, seq,
                        content_raw, msg_raw,
                        role, tool_name, tool_call_id, tokens_estimate,
                        str(created_at) if created_at else now,
                    ),
                )
                inserted += 1

    print(f"  nb_session_messages:      {inserted} rows  (seq 1–{msg_seq_cutoff})")
    return inserted


async def clone_documents(
    db: Database,
    *,
    src_tenant: str,
    dst_tenant: str,
    snapshot_at: str,
) -> int:
    """复制快照时间之前每个文档的最新版本。"""
    async with db.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                """
                SELECT doc_type, doc_name, content, content_hash,
                       version_no, change_source, operator_id, created_at
                FROM nb_tenant_document_versions
                WHERE tenant_key=%s AND created_at<=%s
                ORDER BY doc_type, doc_name, version_no DESC
                """,
                (src_tenant, snapshot_at),
            )
            rows = await cur.fetchall()

    if not rows:
        print("  nb_tenant_documents:      0 rows (no version before snapshot)")
        return 0

    # 每个 (doc_type, doc_name) 只取最新版
    seen: set[tuple] = set()
    unique_rows = []
    for row in rows:
        key = (row[0], row[1])
        if key not in seen:
            seen.add(key)
            unique_rows.append(row)

    now = _now()
    inserted = 0
    async with db.acquire() as conn:
        async with conn.cursor() as cur:
            for row in unique_rows:
                (doc_type, doc_name, content, content_hash,
                 version_no, change_source, operator_id, created_at) = row
                await cur.execute(
                    """
                    INSERT INTO nb_tenant_documents
                        (tenant_key, doc_type, doc_name, content, content_hash,
                         format, version_no, is_active, created_by, updated_by,
                         created_at, updated_at)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,1,%s,%s,%s,%s)
                    ON DUPLICATE KEY UPDATE
                        content=VALUES(content), content_hash=VALUES(content_hash),
                        version_no=VALUES(version_no), updated_at=VALUES(updated_at)
                    """,
                    (
                        dst_tenant, doc_type, doc_name, content, content_hash,
                        "markdown", version_no, change_source, operator_id,
                        str(created_at) if created_at else now, now,
                    ),
                )
                inserted += 1

    print(f"  nb_tenant_documents:      {inserted} rows  ({[r[1] for r in unique_rows]})")
    return inserted


async def clone_memory_entries(
    db: Database,
    *,
    src_tenant: str,
    src_session: str,
    dst_tenant: str,
    dst_session: str,
    snapshot_at: str,
) -> int:
    """按快照时间还原 memory。

    nb_memory_entries 是最终 upsert 表，没有版本历史。优先使用 memory ledger：
    - 第一条 snapshot 之后的 ledger.memory_before_json，代表压缩前状态；
    - 否则使用 snapshot 之前最新 ledger.memory_after_json。
    """
    items: list[dict[str, Any]] = []
    async with db.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                """
                SELECT memory_before_json
                FROM nb_memory_ledgers
                WHERE tenant_key=%s
                  AND session_key=%s
                  AND source='main'
                  AND created_at>=%s
                  AND memory_before_json IS NOT NULL
                ORDER BY created_at ASC
                LIMIT 1
                """,
                (src_tenant, src_session, snapshot_at),
            )
            row = await cur.fetchone()
            if row and row[0]:
                items = _memory_items_from_json(row[0])

            if not items:
                await cur.execute(
                    """
                    SELECT memory_after_json
                    FROM nb_memory_ledgers
                    WHERE tenant_key=%s
                      AND session_key=%s
                      AND source='main'
                      AND completed_at<=%s
                      AND memory_after_json IS NOT NULL
                    ORDER BY completed_at DESC, created_at DESC
                    LIMIT 1
                    """,
                    (src_tenant, src_session, snapshot_at),
                )
                row = await cur.fetchone()
                if row and row[0]:
                    items = _memory_items_from_json(row[0])

            if not items:
                await cur.execute(
                    """
                    SELECT source, memory_type, topic, description, content,
                           token_count, last_referenced_at, created_at
                    FROM nb_memory_entries
                    WHERE tenant_key=%s AND created_at<=%s
                    ORDER BY created_at ASC
                    """,
                    (src_tenant, snapshot_at),
                )
                rows = await cur.fetchall()
                items = [
                    {
                        "source": source,
                        "memory_type": memory_type,
                        "key": topic,
                        "description": description,
                        "content": content,
                        "token_count": token_count,
                        "last_referenced_at": last_referenced_at,
                        "created_at": created_at,
                    }
                    for (
                        source, memory_type, topic, description, content,
                        token_count, last_referenced_at, created_at
                    ) in rows
                ]

    if not items:
        print("  nb_memory_entries:        0 rows")
        return 0

    now = _now()
    inserted = 0
    async with db.acquire() as conn:
        async with conn.cursor() as cur:
            for item in items:
                source = str(item.get("source") or "main")
                memory_type = str(item.get("memory_type") or "chitchat")
                topic = str(item.get("topic") or item.get("key") or "seed")
                description = str(item.get("description") or "")
                content = str(item.get("content") or "")
                token_count = int(item.get("token_count") or 0)
                last_referenced_at = item.get("last_referenced_at")
                created_at = item.get("created_at")
                content = content.replace(src_tenant, dst_tenant).replace(src_session, dst_session)
                await cur.execute(
                    """
                    INSERT INTO nb_memory_entries
                        (tenant_key, source, memory_type, topic, description,
                         content, token_count, last_referenced_at, created_at, updated_at)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                    ON DUPLICATE KEY UPDATE
                        content=VALUES(content), description=VALUES(description),
                        token_count=VALUES(token_count), updated_at=VALUES(updated_at)
                    """,
                    (
                        dst_tenant, source, memory_type, topic, description,
                        content, token_count,
                        _as_dt_text(last_referenced_at) or None,
                        _as_dt_text(created_at) or now,
                        now,
                    ),
                )
                inserted += 1

    print(f"  nb_memory_entries:        {inserted} rows")
    return inserted


def _memory_items_from_json(raw: Any) -> list[dict[str, Any]]:
    try:
        payload = json.loads(raw) if isinstance(raw, str) else raw
    except Exception:
        return []
    if not isinstance(payload, dict):
        return []
    items = payload.get("items") or []
    return [item for item in items if isinstance(item, dict)]


async def clone_skin_profiles(
    db: Database,
    *,
    src_tenant: str,
    src_session: str,
    dst_tenant: str,
    dst_session: str,
    snapshot_at: str,
    limit: int = 3,
) -> int:
    """复制快照时间之前最新 N 条皮肤画像。"""
    async with db.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                """
                SELECT session_key, message_id, image_url, analysis_id,
                       skin_attribute_json, overall_state, advantages_json,
                       signals_json, sync_status, sync_reason,
                       synced_to_user_doc_at, created_at
                FROM nb_tenant_skin_profiles
                WHERE tenant_key=%s AND created_at<=%s
                ORDER BY created_at DESC
                LIMIT %s
                """,
                (src_tenant, snapshot_at, limit),
            )
            rows = await cur.fetchall()

    if not rows:
        print("  nb_tenant_skin_profiles:  0 rows")
        return 0

    now = _now()
    inserted = 0
    async with db.acquire() as conn:
        async with conn.cursor() as cur:
            for row in reversed(rows):  # 按时间升序插入，保持最新在后
                (session_key, message_id, image_url, analysis_id,
                 skin_attribute_json, overall_state, advantages_json,
                 signals_json, sync_status, sync_reason,
                 synced_to_user_doc_at, created_at) = row

                dst_sk = _replace_session_key(str(session_key or ""), src_session, dst_session)
                await cur.execute(
                    """
                    INSERT INTO nb_tenant_skin_profiles
                        (tenant_key, session_key, message_id, image_url, analysis_id,
                         skin_attribute_json, overall_state, advantages_json, signals_json,
                         sync_status, sync_reason, synced_to_user_doc_at, created_at, updated_at)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                    """,
                    (
                        dst_tenant, dst_sk, message_id, image_url, analysis_id,
                        skin_attribute_json, overall_state, advantages_json, signals_json,
                        sync_status, sync_reason,
                        str(synced_to_user_doc_at) if synced_to_user_doc_at else now,
                        str(created_at) if created_at else now,
                        now,
                    ),
                )
                inserted += 1

    print(f"  nb_tenant_skin_profiles:  {inserted} rows")
    return inserted


async def clone_skin_diary_results(
    db: Database,
    *,
    src_tenant: str,
    dst_tenant: str,
    snapshot_at: str,
    limit: int = 2,
) -> int:
    """复制快照时间之前最新 N 条肌肤日记结果。"""
    async with db.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                """
                SELECT state, summary, chips, morning_steps, evening_steps,
                       raw_output, creator, analyzed_at, create_time
                FROM nb_skin_diary_results
                WHERE tenant_key=%s AND deleted=0 AND create_time<=%s
                ORDER BY create_time DESC
                LIMIT %s
                """,
                (src_tenant, snapshot_at, limit),
            )
            rows = await cur.fetchall()

    if not rows:
        print("  nb_skin_diary_results:    0 rows")
        return 0

    now = _now()
    inserted = 0
    async with db.acquire() as conn:
        async with conn.cursor() as cur:
            for row in reversed(rows):
                (state, summary, chips, morning_steps, evening_steps,
                 raw_output, creator, analyzed_at, create_time) = row
                await cur.execute(
                    """
                    INSERT INTO nb_skin_diary_results
                        (tenant_key, state, summary, chips, morning_steps, evening_steps,
                         raw_output, creator, analyzed_at, create_time, updater, update_time)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'clone',%s)
                    """,
                    (
                        dst_tenant, state, summary,
                        chips if isinstance(chips, str) else json.dumps(chips or [], ensure_ascii=False),
                        morning_steps if isinstance(morning_steps, str) else json.dumps(morning_steps or [], ensure_ascii=False),
                        evening_steps if isinstance(evening_steps, str) else json.dumps(evening_steps or [], ensure_ascii=False),
                        raw_output if isinstance(raw_output, str) else json.dumps(raw_output or {}, ensure_ascii=False),
                        creator,
                        str(analyzed_at) if analyzed_at else now,
                        str(create_time) if create_time else now,
                        now,
                    ),
                )
                inserted += 1

    print(f"  nb_skin_diary_results:    {inserted} rows")
    return inserted


async def clone_cabinet_products(
    db: Database,
    *,
    src_tenant: str,
    dst_tenant: str,
    snapshot_at: str,
) -> int:
    """复制快照时间之前已创建的未删除护肤柜产品。"""
    async with db.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                """
                SELECT brand, product_name, category, core_efficacy, core_ingredients,
                       risk_ingredients, commercial_image, expiration_date,
                       storage_conditions, specifications, user_photo, in_cabinet,
                       usage_status, opened_date, opened_expiry, creator, create_time
                FROM nb_skincare_cabinet_product
                WHERE user_id=%s AND deleted=0 AND create_time<=%s
                ORDER BY create_time ASC
                """,
                (src_tenant, snapshot_at),
            )
            rows = await cur.fetchall()

    if not rows:
        print("  nb_skincare_cabinet_product: 0 rows")
        return 0

    now = _now()
    inserted = 0
    async with db.acquire() as conn:
        async with conn.cursor() as cur:
            for row in rows:
                (brand, product_name, category, core_efficacy, core_ingredients,
                 risk_ingredients, commercial_image, expiration_date,
                 storage_conditions, specifications, user_photo, in_cabinet,
                 usage_status, opened_date, opened_expiry, creator, create_time) = row

                await cur.execute(
                    """
                    INSERT INTO nb_skincare_cabinet_product
                        (user_id, brand, product_name, category, core_efficacy,
                         core_ingredients, risk_ingredients, commercial_image,
                         expiration_date, storage_conditions, specifications,
                         user_photo, in_cabinet, usage_status, opened_date,
                         opened_expiry, creator, create_time, updater, update_time)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'clone',%s)
                    """,
                    (
                        dst_tenant, brand, product_name, category,
                        core_efficacy if isinstance(core_efficacy, str) else json.dumps(core_efficacy or [], ensure_ascii=False),
                        core_ingredients if isinstance(core_ingredients, str) else json.dumps(core_ingredients or [], ensure_ascii=False),
                        risk_ingredients if isinstance(risk_ingredients, str) else json.dumps(risk_ingredients or [], ensure_ascii=False),
                        commercial_image or "",
                        str(expiration_date) if expiration_date else None,
                        storage_conditions or "",
                        specifications or "",
                        user_photo or "",
                        int(in_cabinet or 0),
                        usage_status or "using",
                        str(opened_date) if opened_date else None,
                        str(opened_expiry) if opened_expiry else None,
                        creator or "clone",
                        str(create_time) if create_time else now,
                        now,
                    ),
                )
                inserted += 1

    # 打印入柜状态摘要
    in_count = sum(1 for r in rows if int(r[11] or 0) == 1)
    out_count = len(rows) - in_count
    print(
        f"  nb_skincare_cabinet_product: {inserted} rows  "
        f"(in_cabinet={in_count}, not_recorded={out_count})"
    )
    return inserted


async def clone_deep_reports(
    db: Database,
    *,
    src_tenant: str,
    src_session: str,
    dst_tenant: str,
    dst_session: str,
    snapshot_at: str,
    limit: int = 1,
) -> int:
    """复制快照时间之前最新 done 深度报告（nb_slow_model_reports）。"""
    async with db.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                """
                SELECT report_id, session_id, status, model_name, model_version,
                       trace_id, overview_json, decode_json, secret_json, track_json,
                       raw_input_json, summary, creator, create_time
                FROM nb_slow_model_reports
                WHERE user_id=%s AND deleted=0 AND status='done' AND create_time<=%s
                ORDER BY create_time DESC
                LIMIT %s
                """,
                (src_tenant, snapshot_at, limit),
            )
            rows = await cur.fetchall()

    if not rows:
        print("  nb_slow_model_reports:    0 rows (no done report found)")
        return 0

    now = _now()
    inserted = 0
    async with db.acquire() as conn:
        async with conn.cursor() as cur:
            for row in rows:
                (report_id, session_id, status, model_name, model_version,
                 trace_id, overview_json, decode_json, secret_json, track_json,
                 raw_input_json, summary, creator, create_time) = row

                # report_id 加后缀防冲突
                dst_report_id = f"{report_id}_clone_{dst_tenant[:8]}"
                dst_sid = _replace_session_key(str(session_id or ""), src_session, dst_session)

                await cur.execute(
                    """
                    INSERT INTO nb_slow_model_reports
                        (report_id, user_id, session_id, status, model_name, model_version,
                         trace_id, overview_json, decode_json, secret_json, track_json,
                         raw_input_json, summary, creator, create_time,
                         updater, update_time)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'clone',%s)
                    ON DUPLICATE KEY UPDATE update_time=VALUES(update_time)
                    """,
                    (
                        dst_report_id, dst_tenant, dst_sid, status,
                        model_name, model_version, trace_id,
                        overview_json, decode_json, secret_json, track_json,
                        raw_input_json, summary, creator,
                        str(create_time) if create_time else now,
                        now,
                    ),
                )
                inserted += 1

    print(f"  nb_slow_model_reports:    {inserted} rows")
    return inserted


async def clone_image_jobs(
    db: Database,
    *,
    src_tenant: str,
    src_session: str,
    dst_tenant: str,
    dst_session: str,
    snapshot_at: str,
    limit: int = 3,
) -> int:
    """复制快照时间之前最新 N 条成功图片分析记录。"""
    async with db.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                """
                SELECT job_id, session_key, message_id, image_id, image_ref,
                       focus, status, result_json, summary_text, created_at
                FROM nb_image_analysis_jobs
                WHERE tenant_key=%s AND status IN ('succeeded','user_md_synced')
                  AND created_at<=%s
                ORDER BY created_at DESC
                LIMIT %s
                """,
                (src_tenant, snapshot_at, limit),
            )
            rows = await cur.fetchall()

    if not rows:
        print("  nb_image_analysis_jobs:   0 rows")
        return 0

    now = _now()
    inserted = 0
    async with db.acquire() as conn:
        async with conn.cursor() as cur:
            for row in reversed(rows):
                (job_id, session_key, message_id, image_id, image_ref,
                 focus, status, result_json, summary_text, created_at) = row

                dst_sk = _replace_session_key(str(session_key or ""), src_session, dst_session)
                dst_job_id = f"{job_id}_clone"
                dst_image_id = f"{image_id}_clone" if image_id else ""

                await cur.execute(
                    """
                    INSERT IGNORE INTO nb_image_analysis_jobs
                        (job_id, tenant_key, session_key, message_id, image_id, image_ref,
                         focus, status, result_json, summary_text,
                         created_at, updated_at)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                    """,
                    (
                        dst_job_id, dst_tenant, dst_sk, message_id,
                        dst_image_id, image_ref,
                        focus, status, result_json, summary_text,
                        str(created_at) if created_at else now,
                        now,
                    ),
                )
                inserted += 1

    print(f"  nb_image_analysis_jobs:   {inserted} rows")
    return inserted


async def clone_tenant_state(
    db: Database,
    *,
    src_tenant: str,
    dst_tenant: str,
    dst_session: str,
) -> int:
    """复制 nb_tenant_state（journey / stage）。"""
    async with db.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                """
                SELECT journey_json
                FROM nb_tenant_state
                WHERE tenant_key=%s
                LIMIT 1
                """,
                (src_tenant,),
            )
            row = await cur.fetchone()

    if not row:
        print("  nb_tenant_state:          0 rows")
        return 0

    (journey_json,) = row
    now = _now()

    async with db.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                """
                INSERT INTO nb_tenant_state
                    (tenant_key, primary_session_key, last_user_activity_at,
                     updated_at, journey_json)
                VALUES (%s,%s,%s,%s,%s)
                ON DUPLICATE KEY UPDATE
                    journey_json=VALUES(journey_json),
                    primary_session_key=VALUES(primary_session_key),
                    updated_at=VALUES(updated_at)
                """,
                (dst_tenant, dst_session, now, now, journey_json),
            )

    journey = {}
    if journey_json:
        try:
            journey = json.loads(journey_json) if isinstance(journey_json, str) else journey_json
        except Exception:
            pass
    stage = (journey.get("stage") or "unknown") if isinstance(journey, dict) else "unknown"
    print(f"  nb_tenant_state:          1 row   (stage={stage})")
    return 1


async def guard_dst_tenant(db: Database, dst_tenant: str, *, force: bool) -> None:
    """如果目标租户已有数据且未开启 --force，中止操作。"""
    async with db.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "SELECT COUNT(*) FROM nb_session_messages WHERE tenant_key=%s LIMIT 1",
                (dst_tenant,),
            )
            row = await cur.fetchone()
    count = row[0] if row else 0
    if count > 0 and not force:
        print(
            f"\n[ERROR] 目标租户 '{dst_tenant}' 已有 {count} 条消息记录。\n"
            "  请先手动清理，或加 --force 覆盖。"
        )
        sys.exit(1)


# ─────────────────────────────────────────────────────────────────────────────
# 可被 runner / GEPA harness 直接 import 的库函数
# ─────────────────────────────────────────────────────────────────────────────

async def clone_to_tenant(
    db: Database,
    *,
    src_tenant: str,
    src_session: str,
    dst_tenant: str,
    dst_session: str,
    msg_seq_cutoff: int,
    snapshot_at: str | None = None,
    profile_limit: int = 3,
    diary_limit: int = 2,
    image_limit: int = 3,
    force: bool = False,
) -> None:
    """把源租户在 msg_seq_cutoff 时间点的状态复制到 dst_tenant/dst_session。

    可被 runner._apply_seed() 或测试代码直接调用，不依赖 argparse / CLI。

    Args:
        db:             已连接的 Database 实例（调用方负责生命周期）。
        src_tenant:     源租户 key，例如 "395"。
        src_session:    源会话 key，例如 "main:session_395_..."。
        dst_tenant:     目标租户 key（fresh test tenant）。
        dst_session:    目标会话 key（由 runner 生成）。
        msg_seq_cutoff: 只复制 seq <= 此值的历史消息，其余数据按对应快照时间过滤。
        snapshot_at:    显式指定业务快照时间（ISO datetime string）；
                        为 None 时自动用 cutoff 消息的 created_at。
        profile_limit:  最多复制几条皮肤画像（默认 3）。
        diary_limit:    最多复制几条肌肤日记结果（默认 2）。
        image_limit:    最多复制几条图片分析记录（默认 3）。
        force:          目标租户已有数据时是否跳过而非报错（默认 False）。
    """
    resolved_at = await resolve_snapshot_at(
        db,
        src_tenant=src_tenant,
        src_session=src_session,
        msg_seq_cutoff=msg_seq_cutoff,
        explicit=snapshot_at or "",
    )

    # 目标租户已有数据时的处理
    async with db.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "SELECT COUNT(*) FROM nb_session_messages WHERE tenant_key=%s LIMIT 1",
                (dst_tenant,),
            )
            row = await cur.fetchone()
    existing = row[0] if row else 0
    if existing > 0:
        if force:
            from loguru import logger as _log
            _log.warning(
                "clone_to_tenant: dst_tenant={} already has {} messages, "
                "force=True so proceeding (may produce duplicates).",
                dst_tenant, existing,
            )
        else:
            raise RuntimeError(
                f"clone_to_tenant: dst_tenant '{dst_tenant}' already has "
                f"{existing} message rows. Pass force=True to skip this guard."
            )

    await clone_tenant_state(db, src_tenant=src_tenant, dst_tenant=dst_tenant, dst_session=dst_session)
    await clone_sessions(
        db,
        src_tenant=src_tenant, src_session=src_session,
        dst_tenant=dst_tenant, dst_session=dst_session,
        msg_seq_cutoff=msg_seq_cutoff,
    )
    await clone_session_messages(
        db,
        src_tenant=src_tenant, src_session=src_session,
        dst_tenant=dst_tenant, dst_session=dst_session,
        msg_seq_cutoff=msg_seq_cutoff,
    )
    await clone_documents(
        db, src_tenant=src_tenant, dst_tenant=dst_tenant, snapshot_at=resolved_at,
    )
    await clone_memory_entries(
        db,
        src_tenant=src_tenant, src_session=src_session,
        dst_tenant=dst_tenant, dst_session=dst_session,
        snapshot_at=resolved_at,
    )
    await clone_skin_profiles(
        db,
        src_tenant=src_tenant, src_session=src_session,
        dst_tenant=dst_tenant, dst_session=dst_session,
        snapshot_at=resolved_at,
        limit=profile_limit,
    )
    await clone_skin_diary_results(
        db,
        src_tenant=src_tenant, dst_tenant=dst_tenant,
        snapshot_at=resolved_at,
        limit=diary_limit,
    )
    await clone_cabinet_products(
        db, src_tenant=src_tenant, dst_tenant=dst_tenant, snapshot_at=resolved_at,
    )
    await clone_deep_reports(
        db,
        src_tenant=src_tenant, src_session=src_session,
        dst_tenant=dst_tenant, dst_session=dst_session,
        snapshot_at=resolved_at,
    )
    await clone_image_jobs(
        db,
        src_tenant=src_tenant, src_session=src_session,
        dst_tenant=dst_tenant, dst_session=dst_session,
        snapshot_at=resolved_at,
        limit=image_limit,
    )


# ─────────────────────────────────────────────────────────────────────────────
# 主流程
# ─────────────────────────────────────────────────────────────────────────────

async def run(args: argparse.Namespace) -> None:
    src_tenant = str(args.src_tenant)
    src_session = str(args.src_session)
    dst_tenant = str(args.dst_tenant)
    cutoff = int(args.msg_seq_cutoff)

    # dst_session：默认将 src_session 里的 tenant 部分替换
    if args.dst_session:
        dst_session = str(args.dst_session)
    else:
        dst_session = src_session.replace(src_tenant, dst_tenant)

    db_kwargs = make_db_kwargs()
    db = Database(**db_kwargs)
    await db.connect()

    try:
        snapshot_at = await resolve_snapshot_at(
            db,
            src_tenant=src_tenant,
            src_session=src_session,
            msg_seq_cutoff=cutoff,
            explicit=str(args.snapshot_at or "").strip(),
        )

        print(f"\n{'='*60}")
        print(f"  clone_tenant_snapshot")
        print(f"  src: {src_tenant}  session={src_session}")
        print(f"  dst: {dst_tenant}  session={dst_session}")
        print(f"  msg_seq_cutoff: {cutoff}")
        print(f"  snapshot_at: {snapshot_at}")
        print(f"{'='*60}\n")

        await guard_dst_tenant(db, dst_tenant, force=bool(args.force))

        print("Cloning tables:")
        await clone_tenant_state(db, src_tenant=src_tenant, dst_tenant=dst_tenant, dst_session=dst_session)
        await clone_sessions(
            db,
            src_tenant=src_tenant, src_session=src_session,
            dst_tenant=dst_tenant, dst_session=dst_session,
            msg_seq_cutoff=cutoff,
        )
        await clone_session_messages(
            db,
            src_tenant=src_tenant, src_session=src_session,
            dst_tenant=dst_tenant, dst_session=dst_session,
            msg_seq_cutoff=cutoff,
        )
        await clone_documents(
            db,
            src_tenant=src_tenant,
            dst_tenant=dst_tenant,
            snapshot_at=snapshot_at,
        )
        await clone_memory_entries(
            db,
            src_tenant=src_tenant,
            src_session=src_session,
            dst_tenant=dst_tenant,
            dst_session=dst_session,
            snapshot_at=snapshot_at,
        )
        await clone_skin_profiles(
            db,
            src_tenant=src_tenant, src_session=src_session,
            dst_tenant=dst_tenant, dst_session=dst_session,
            snapshot_at=snapshot_at,
            limit=args.profile_limit,
        )
        await clone_skin_diary_results(
            db,
            src_tenant=src_tenant, dst_tenant=dst_tenant,
            snapshot_at=snapshot_at,
            limit=args.diary_limit,
        )
        await clone_cabinet_products(
            db,
            src_tenant=src_tenant,
            dst_tenant=dst_tenant,
            snapshot_at=snapshot_at,
        )
        await clone_deep_reports(
            db,
            src_tenant=src_tenant, src_session=src_session,
            dst_tenant=dst_tenant, dst_session=dst_session,
            snapshot_at=snapshot_at,
        )
        await clone_image_jobs(
            db,
            src_tenant=src_tenant, src_session=src_session,
            dst_tenant=dst_tenant, dst_session=dst_session,
            snapshot_at=snapshot_at,
            limit=args.image_limit,
        )

        print(f"\n{'='*60}")
        print("  Done. Scenario YAML header:")
        print(f"{'='*60}")
        print(f"""
id: test_395_before_sunscreen
name: 复现产品图之前的状态（tenant 395 seq<={cutoff}）
agent: main
tenant_key: "{dst_tenant}"
session_key: "{dst_session}"
initial_stage: explore   # 按实际情况修改
wait_side_effects_s: 2
# seed: 不需要，数据已从真实租户克隆

turns:
  - user: "你好"       # 第一轮可以先用 warmup 验证状态加载正确
    phase: warmup
    measure: false
    hard_assertions:
      - reply_non_empty: true

  # 在这里接产品图片流程……
""")

    finally:
        await db.close()


def main() -> None:
    parser = argparse.ArgumentParser(
        description="克隆真实租户快照到测试租户（截断 session messages）",
    )
    parser.add_argument(
        "--src-tenant", required=True,
        help="源租户 key，例如 395",
    )
    parser.add_argument(
        "--src-session", required=True,
        help="源会话 key，例如 main:session_395_xxx",
    )
    parser.add_argument(
        "--dst-tenant", required=True,
        help="目标测试租户 key，例如 test_395_before_sunscreen_20260610",
    )
    parser.add_argument(
        "--dst-session", default="",
        help="目标会话 key（留空则自动从 src-session 替换 tenant 部分）",
    )
    parser.add_argument(
        "--msg-seq-cutoff", type=int, required=True,
        help="只复制 seq <= 此值的 session messages，例如 58",
    )
    parser.add_argument(
        "--snapshot-at", default="",
        help="业务快照时间，格式 YYYY-mm-dd HH:MM:SS；留空则使用 cutoff 消息 created_at",
    )
    parser.add_argument(
        "--profile-limit", type=int, default=3,
        help="复制最新 N 条皮肤画像（默认 3）",
    )
    parser.add_argument(
        "--diary-limit", type=int, default=2,
        help="复制最新 N 条肌肤日记结果（默认 2）",
    )
    parser.add_argument(
        "--image-limit", type=int, default=3,
        help="复制最新 N 条图片分析记录（默认 3）",
    )
    parser.add_argument(
        "--force", action="store_true",
        help="目标租户已有数据时强制覆盖（INSERT IGNORE / ON DUPLICATE KEY UPDATE）",
    )
    args = parser.parse_args()
    asyncio.run(run(args))


if __name__ == "__main__":
    main()
