"""精准清理并重置 Mojing 测试数据库（PostgreSQL）与 Redis 缓存，构建干净的 7 人演示与记忆测试环境。

用法：
  ./.venv/bin/python eval/reset_clean_test_env.py --dry-run   # 默认：只统计影响行数，不做任何修改
  ./.venv/bin/python eval/reset_clean_test_env.py --execute   # 执行事务性清理并还原 7 套干净 USER.md 基线
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from typing import Any

import psycopg
import redis
from dotenv import load_dotenv

KEPT_PERSONAS: tuple[tuple[str, str, bool], ...] = (
    ("a5a25557-7750-4b20-91cf-cb20f4c621b3", "杨小镜", True),
    ("1f6bb740-9d93-4301-b4f3-8b59beab79b7", "林知夏", True),
    ("ecc95b7b-2fb1-45a2-a2e2-5c08e756f2fe", "温雅琴", True),
    ("12ee3ae2-a413-4117-84cf-f6e1b9e899b3", "周子轩", True),
    ("bad85822-0fcf-4e40-8521-cc83ccd6c406", "沈秋瑜", True),
    ("09a657e8-4ba9-4b2a-95be-8fda93bb851f", "陈小宇", True),
    ("728984f6-a024-4460-8b0b-9fb58eec386c", "陈知夏", False),
)
KEPT_USER_IDS: list[str] = [uid for uid, _, _ in KEPT_PERSONAS]

# 全量清空的 Agent 运行时会话、历史、缓存与 LangGraph Checkpoint 表
FULL_CLEAR_TABLES: tuple[str, ...] = (
    "agent.agent_document_versions",
    "agent.agent_document_block_meta",
    "agent.agent_documents",
    "agent.agent_messages",
    "agent.agent_sessions",
    "agent.agent_memory_entries",
    "agent.agent_memory_ledgers",
    "agent.agent_obligations",
    "agent.agent_runtime_task_events",
    "agent.agent_runtime_tasks",
    "agent.agent_tool_invocations",
    "agent.agent_completion_events",
    "agent.agent_subagent_runs",
    "agent.agent_subagent_artifacts",
    "agent.agent_llm_prefix_caches",
    "agent.agent_llm_session_caches",
    "agent.agent_action_usage",
    "agent.agent_user_state",
    "agent.token_ledger",
    "public.checkpoint_writes",
    "public.checkpoint_blobs",
    "public.checkpoints",
    "backend.chat_messages",
    "backend.chat_sessions",
    "backend.backend_tasks",
    "backend.notifications",
    "backend.mq_consumed_messages",
)

REDIS_DELETE_PATTERNS: tuple[str, ...] = (
    "u:test_user_*",
    "u:student_user_*",
    "chat:user:*",
    "rate_limit:career_match:*",
    "rate_limit:fraud_check:*",
    "rate_limit:interview_chat:*",
    "rate_limit:test_client:*",
    "stream:agent_audit_logs",
    "mojing:ratelimit:tenant:spam_attacker_*",
    "mojing:*:user_notify:*",
)


def _canonical_document_id(tenant_key: str, doc_type: str, doc_name: str) -> str:
    return hashlib.sha256(f"{tenant_key}:{doc_type}:{doc_name}".encode("utf-8")).hexdigest()[:32]


def _get_table_columns(cur: psycopg.Cursor[Any], qualified_table: str) -> set[str]:
    schema, table = qualified_table.split(".", 1)
    cur.execute(
        """
        SELECT column_name
        FROM information_schema.columns
        WHERE table_schema = %s AND table_name = %s
        """,
        (schema, table),
    )
    return {str(row[0]) for row in cur.fetchall()}


def _capture_clean_user_baselines(cur: psycopg.Cursor[Any]) -> dict[str, str]:
    baselines: dict[str, str] = {}
    for uid, name, requires_seed_profile in KEPT_PERSONAS:
        if requires_seed_profile:
            cur.execute(
                """
                SELECT content_markdown
                FROM agent.agent_documents
                WHERE tenant_key = %s
                  AND document_name = 'USER.md'
                  AND deleted = false
                  AND content_markdown LIKE %s
                ORDER BY updated_at ASC
                LIMIT 1
                """,
                (uid, "# User Profile (%"),
            )
        else:
            cur.execute(
                """
                SELECT content_markdown
                FROM agent.agent_documents
                WHERE tenant_key = %s
                  AND document_name = 'USER.md'
                  AND deleted = false
                ORDER BY updated_at ASC
                LIMIT 1
                """,
                (uid,),
            )
        row = cur.fetchone()
        if row is None or not str(row[0] or "").strip():
            raise RuntimeError(f"Missing clean USER.md baseline for kept persona {name} ({uid})")
        baselines[uid] = str(row[0])
    return baselines


def _fetch_kept_context(cur: psycopg.Cursor[Any]) -> tuple[list[str], list[str]]:
    cur.execute(
        """
        SELECT DISTINCT device_id::text
        FROM backend.user_device_bindings
        WHERE user_id = ANY(%s::uuid[]) AND device_id IS NOT NULL
        UNION
        SELECT DISTINCT primary_device_id::text
        FROM backend.users
        WHERE id = ANY(%s::uuid[]) AND primary_device_id IS NOT NULL
        """,
        (KEPT_USER_IDS, KEPT_USER_IDS),
    )
    kept_device_ids = [str(row[0]) for row in cur.fetchall() if row[0]]

    cur.execute(
        """
        SELECT mobile, email
        FROM backend.users
        WHERE id = ANY(%s::uuid[])
        """,
        (KEPT_USER_IDS,),
    )
    kept_targets: list[str] = []
    for mobile, email in cur.fetchall():
        if mobile:
            kept_targets.append(str(mobile))
        if email:
            kept_targets.append(str(email))
    return kept_device_ids, sorted(set(kept_targets))


def _build_filtered_cleanup_specs(
    cur: psycopg.Cursor[Any],
    *,
    kept_device_ids: list[str],
    kept_targets: list[str],
) -> list[tuple[str, str, tuple[Any, ...]]]:
    specs: list[tuple[str, str, tuple[Any, ...]]] = []

    specs.append(("agent.personal_rag_chunks", "tenant_key <> ALL(%s)", (KEPT_USER_IDS,)))

    media_agent_cols = _get_table_columns(cur, "agent.agent_media_assets")
    if "tenant_key" in media_agent_cols:
        specs.append(("agent.agent_media_assets", "tenant_key <> ALL(%s)", (KEPT_USER_IDS,)))
    elif "user_id" in media_agent_cols:
        specs.append(("agent.agent_media_assets", "user_id <> ALL(%s)", (KEPT_USER_IDS,)))

    for tbl in ("backend.auth_tokens", "backend.auth_identities", "backend.user_device_bindings"):
        cols = _get_table_columns(cur, tbl)
        if "user_id" in cols:
            specs.append((tbl, "user_id IS NULL OR user_id <> ALL(%s::uuid[])", (KEPT_USER_IDS,)))

    ver_cols = _get_table_columns(cur, "backend.auth_verification_events")
    if "user_id" in ver_cols:
        specs.append(
            ("backend.auth_verification_events", "user_id IS NULL OR user_id <> ALL(%s::uuid[])", (KEPT_USER_IDS,))
        )
    elif "target" in ver_cols:
        if kept_targets:
            specs.append(("backend.auth_verification_events", "target IS NULL OR target <> ALL(%s)", (kept_targets,)))
        else:
            specs.append(("backend.auth_verification_events", "TRUE", ()))

    for tbl in ("backend.device_pairing_sessions", "backend.device_commands"):
        cols = _get_table_columns(cur, tbl)
        if "user_id" in cols and "device_id" in cols and kept_device_ids:
            specs.append(
                (
                    tbl,
                    "(user_id IS NULL OR user_id <> ALL(%s::uuid[])) AND (device_id IS NULL OR device_id <> ALL(%s::uuid[]))",
                    (KEPT_USER_IDS, kept_device_ids),
                )
            )
        elif "user_id" in cols:
            specs.append((tbl, "user_id IS NULL OR user_id <> ALL(%s::uuid[])", (KEPT_USER_IDS,)))

    for tbl in (
        "backend.device_mqtt_inbound_events",
        "backend.device_mqtt_credentials",
        "backend.device_state_current",
        "backend.device_tokens",
        "backend.device_licenses",
    ):
        cols = _get_table_columns(cur, tbl)
        if "device_id" in cols:
            if kept_device_ids:
                specs.append((tbl, "device_id IS NULL OR device_id <> ALL(%s::uuid[])", (kept_device_ids,)))
            else:
                specs.append((tbl, "TRUE", ()))

    if kept_device_ids:
        specs.append(("backend.devices", "id <> ALL(%s::uuid[])", (kept_device_ids,)))
    else:
        specs.append(("backend.devices", "TRUE", ()))

    specs.append(
        ("backend.media_assets", "user_id IS NOT NULL AND user_id <> ALL(%s::uuid[])", (KEPT_USER_IDS,))
    )

    dash_cols = _get_table_columns(cur, "dashboard.app_behavior_events")
    if "user_id" in dash_cols:
        specs.append(
            ("dashboard.app_behavior_events", "user_id IS NULL OR user_id <> ALL(%s::uuid[])", (KEPT_USER_IDS,))
        )

    # 校验并确认保留业务表不被误删，仅防呆清理孤立非保留用户行
    for tbl in (
        "backend.hitl_approvals",
        "backend.skincare_cabinet_products",
        "backend.skin_analyses",
        "backend.deep_reports",
        "backend.skin_diaries",
    ):
        specs.append((tbl, "user_id <> ALL(%s::uuid[])", (KEPT_USER_IDS,)))

    specs.append(("backend.users", "id <> ALL(%s::uuid[])", (KEPT_USER_IDS,)))
    return specs


def _collect_redis_garbage_keys(r: redis.Redis) -> list[str]:
    to_delete: set[str] = set()
    for pat in REDIS_DELETE_PATTERNS:
        if "*" in pat:
            for key in r.scan_iter(match=pat, count=500):
                if not str(key).startswith("mojing:tasks:"):
                    to_delete.add(str(key))
        else:
            if r.exists(pat) and not pat.startswith("mojing:tasks:"):
                to_delete.add(pat)
    return sorted(to_delete)


def run_reset(*, execute: bool) -> dict[str, Any]:
    load_dotenv(".env")
    dsn = os.environ["AGENT_POSTGRES_DSN"].strip()
    redis_url = os.environ["RUNTIME_TASK_REDIS_URL"].strip()

    report: dict[str, Any] = {
        "mode": "EXECUTE" if execute else "DRY_RUN",
        "kept_users": len(KEPT_USER_IDS),
        "pg_deleted": {},
        "pg_preserved": {},
        "redis_deleted_count": 0,
    }

    with psycopg.connect(dsn) as conn:
        with conn.cursor() as cur:
            baselines = _capture_clean_user_baselines(cur)
            kept_device_ids, kept_targets = _fetch_kept_context(cur)
            report["kept_devices"] = len(kept_device_ids)
            filter_specs = _build_filtered_cleanup_specs(
                cur,
                kept_device_ids=kept_device_ids,
                kept_targets=kept_targets,
            )

            if not execute:
                for tbl in FULL_CLEAR_TABLES:
                    cur.execute(f"SELECT count(*) FROM {tbl}")
                    report["pg_deleted"][tbl] = int(cur.fetchone()[0])
                for tbl, where_sql, params in filter_specs:
                    cur.execute(f"SELECT count(*) FROM {tbl} WHERE {where_sql}", params)
                    report["pg_deleted"][tbl] = int(cur.fetchone()[0])
            else:
                with conn.transaction():
                    for tbl in FULL_CLEAR_TABLES:
                        cur.execute(f"DELETE FROM {tbl}")
                        report["pg_deleted"][tbl] = int(cur.rowcount or 0)
                    for tbl, where_sql, params in filter_specs:
                        cur.execute(f"DELETE FROM {tbl} WHERE {where_sql}", params)
                        report["pg_deleted"][tbl] = int(cur.rowcount or 0)

                    for uid, _, _ in KEPT_PERSONAS:
                        content = baselines[uid]
                        content_hash = hashlib.sha256(content.encode("utf-8")).hexdigest()
                        doc_id = _canonical_document_id(uid, "user", "USER.md")
                        meta = {
                            "content_hash": content_hash,
                            "format": "markdown",
                            "change_source": "clean_baseline_reset",
                            "operator_id": "reset_clean_test_env",
                        }
                        cur.execute(
                            """
                            INSERT INTO agent.agent_documents
                                (document_id, user_id, tenant_key, document_type, document_name,
                                 content_markdown, content_json, version, source_task_id,
                                 metadata_json, created_at, updated_at, deleted)
                            VALUES
                                (%s, %s, %s, 'user', 'USER.md',
                                 %s, '{}'::jsonb, 1, 'clean_baseline_reset',
                                 %s::jsonb, now(), now(), false)
                            """,
                            (doc_id, uid, uid, content, json.dumps(meta, ensure_ascii=False)),
                        )
                    report["pg_restored_user_docs"] = len(KEPT_PERSONAS)

            for check_tbl in (
                "backend.users",
                "backend.skincare_cabinet_products",
                "backend.skin_analyses",
                "backend.deep_reports",
                "backend.skin_diaries",
                "backend.devices",
                "backend.user_device_bindings",
                "agent.agent_documents",
                "agent.personal_rag_chunks",
                "agent.skinvault_rag_chunks",
                "agent.agent_sessions",
                "agent.agent_messages",
                "agent.agent_memory_entries",
                "agent.agent_obligations",
                "public.checkpoints",
            ):
                cur.execute(f"SELECT count(*) FROM {check_tbl}")
                report["pg_preserved"][check_tbl] = int(cur.fetchone()[0])

    r = redis.from_url(redis_url, decode_responses=True)
    redis_targets = _collect_redis_garbage_keys(r)
    if execute and redis_targets:
        deleted = 0
        for i in range(0, len(redis_targets), 200):
            deleted += int(r.delete(*redis_targets[i : i + 200]) or 0)
        report["redis_deleted_count"] = deleted
    else:
        report["redis_deleted_count"] = len(redis_targets)
    report["redis_remaining_count"] = int(len(r.keys("*")))
    return report


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Reset Mojing Postgres + Redis to a clean 7-persona demo state.")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--dry-run", action="store_true", help="Inspect affected counts without mutating DB/Redis (default)")
    group.add_argument("--execute", action="store_true", help="Execute transactional DB reset and Redis garbage cleanup")
    args = parser.parse_args(argv)
    result = run_reset(execute=bool(args.execute))
    print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
