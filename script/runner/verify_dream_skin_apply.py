"""验证 dream skin-apply 路径：UpsertMemoryEntryTool 在非 test_ 租户上
以 memory_type='skin' 写入 source='main' 记忆。

运行方式（从 SimpleClaw/ 目录）：
    .venv/bin/python -m script.runner.verify_dream_skin_apply

验证逻辑：
1. 构建 container（真实 DB + LLM 凭据）
2. 用非 test_ 租户（prod_like_verify_XXX）种入 2 条 skin_profiles +
   2 条重复 skin 记忆（模拟待整合的冗余状态）
3. 直接实例化 UpsertMemoryEntryTool(allowed=False, skin_apply_allowed=True)
   调用 execute(memory_type='skin', source='main', ...)
4. 查询 nb_memory_entries，确认 skin 条目确实写入了真实 DB
5. 打印结果（PASS / FAIL）
"""

from __future__ import annotations

import asyncio
import json
import sys
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv

load_dotenv(str(ROOT / ".env"))

from Mojing.api.container import build_container
from Mojing.dream.tools.write import UpsertMemoryEntryTool
from Mojing.storage.memory_repo import MySQLMemory


async def _seed_skin_profiles(container, *, tenant_key: str, session_key: str) -> None:
    """植入两条鼻翼黑头 skin_profiles（轻度→重度，制造真实趋势）。"""
    import hashlib
    from datetime import datetime

    profiles = [
        {
            "image_url": "http://example.test/verify_d1.jpg",
            "created_at": "2026-05-20 09:00:00",
            "overall_state": "鼻翼黑头轻度，整体稳定。",
            "signals": json.dumps([
                {"signalCode": "黑头", "severity": "轻度", "locationText": "鼻翼",
                 "careSuggestion": "温和清洁"}
            ], ensure_ascii=False),
        },
        {
            "image_url": "http://example.test/verify_d2.jpg",
            "created_at": "2026-06-02 09:00:00",
            "overall_state": "鼻翼黑头明显加重，需要重点关注。",
            "signals": json.dumps([
                {"signalCode": "黑头", "severity": "重度", "locationText": "鼻翼",
                 "careSuggestion": "温和清洁，避免过度刺激"}
            ], ensure_ascii=False),
        },
    ]
    now = datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")
    async with container.db.acquire() as conn:
        async with conn.cursor() as cur:
            for p in profiles:
                analysis_id = hashlib.md5(p["image_url"].encode()).hexdigest()
                await cur.execute(
                    """
                    INSERT INTO nb_tenant_skin_profiles
                        (tenant_key, session_key, message_id, image_url, analysis_id,
                         skin_attribute_json, overall_state, advantages_json, signals_json,
                         sync_status, sync_reason, synced_to_user_doc_at, created_at, updated_at)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        tenant_key, session_key, "",
                        p["image_url"], analysis_id,
                        json.dumps({"stage": {"name": "年轻肌"}}, ensure_ascii=False),
                        p["overall_state"],
                        json.dumps([], ensure_ascii=False),
                        p["signals"],
                        "synced", "verify_script", now,
                        p["created_at"], now,
                    ),
                )


async def _seed_duplicate_skin_memories(container, *, tenant_key: str) -> None:
    """植入两条重复 skin 记忆，模拟 dream 应整合的冗余条目。"""
    memory = MySQLMemory(db=container.db, tenant_key=tenant_key, source="main")
    await memory.store(
        "皮肤问题",
        "2026-05-20 鼻翼黑头轻度，温和清洁即可，整体稳定。",
        description="鼻翼黑头早期记录",
        memory_type="skin",
    )
    await memory.store(
        "皮肤记录",
        "2026-06-02 鼻翼黑头明显加重（重度），需要重点关注。",
        description="鼻翼黑头近期加重",
        memory_type="skin",
    )


async def _query_skin_entries(container, *, tenant_key: str, source: str = "main") -> list[dict]:
    """查询 nb_memory_entries 中该租户/source 的所有 skin 条目。"""
    async with container.db.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                """
                SELECT topic, description, content, memory_type, created_at, updated_at
                  FROM nb_memory_entries
                 WHERE tenant_key = %s AND source = %s AND memory_type = 'skin'
                 ORDER BY created_at DESC
                """,
                (tenant_key, source),
            )
            rows = await cur.fetchall()
    return [
        {
            "topic": r[0],
            "description": r[1],
            "content": r[2],
            "memory_type": r[3],
            "created_at": str(r[4] or ""),
            "updated_at": str(r[5] or ""),
        }
        for r in rows
    ]


async def main() -> None:
    # 使用非 test_ 前缀的租户键，模拟生产环境租户
    tenant_key = f"prod_like_verify_{uuid.uuid4().hex[:8]}"
    session_key = f"main:{tenant_key}"
    job_id = f"verify_{uuid.uuid4().hex[:12]}"

    print(f"=== verify_dream_skin_apply ===")
    print(f"tenant_key  : {tenant_key}")
    print(f"job_id      : {job_id}")
    print()

    container = await build_container()
    try:
        # Step 1: 种入 skin_profiles
        print("[1] 种入 2 条 skin_profiles（鼻翼黑头 轻度→重度）...")
        await _seed_skin_profiles(container, tenant_key=tenant_key, session_key=session_key)
        print("    OK")

        # Step 2: 种入重复 skin 记忆
        print("[2] 种入 2 条重复 skin 记忆（模拟待整合的冗余条目）...")
        await _seed_duplicate_skin_memories(container, tenant_key=tenant_key)
        seeded = await _query_skin_entries(container, tenant_key=tenant_key)
        print(f"    种入后查到 {len(seeded)} 条 skin 记忆")
        for e in seeded:
            print(f"      topic={e['topic']!r}  memory_type={e['memory_type']!r}")

        # Step 3: 直接调用 UpsertMemoryEntryTool（allowed=False，skin_apply_allowed=True）
        # 这模拟生产路径：非 test_ 租户，全量 mutation 关闭，但 skin 写入被特殊授权
        print()
        print("[3] 调用 UpsertMemoryEntryTool(allowed=False, skin_apply_allowed=True)...")
        print("    → 验证 skin_ok 分支在非 test_ 租户上正常写入")
        tool = UpsertMemoryEntryTool(
            db=container.db,
            tenant_key=tenant_key,
            allowed=False,           # 生产租户：全量 mutation 关闭
            skin_apply_allowed=True, # skin 写入特殊授权（所有租户）
            job_id=job_id,
            default_source="main",
        )
        consolidated_content = (
            "【整合记录】鼻翼黑头趋势（2026-05-20 → 2026-06-02）：\n"
            "- 2026-05-20：轻度，温和清洁即可，整体稳定。\n"
            "- 2026-06-02：明显加重（重度），建议水杨酸，避免过度刺激。\n"
            "趋势：加重。建议持续关注并调整洁面方案。"
        )
        result = await tool.execute(
            memory_type="skin",
            source="main",
            topic="鼻翼黑头趋势整合",
            description="dream 整合的鼻翼黑头时间线（2026-05-20 → 2026-06-02）",
            content=consolidated_content,
            reason="两条冗余 skin 记忆时间线重叠，整合为单一趋势记录以减少噪声。",
        )
        result_data = json.loads(result.content)
        print(f"    tool result: {json.dumps(result_data, ensure_ascii=False)}")

        # Step 4: 查询 DB，确认 skin 条目已写入
        print()
        print("[4] 查询 nb_memory_entries 确认写入...")
        entries_after = await _query_skin_entries(container, tenant_key=tenant_key)
        consolidated = [e for e in entries_after if e["topic"] == "鼻翼黑头趋势整合"]

        print(f"    查到 {len(entries_after)} 条 skin 条目（含整合前种入的 2 条）")
        for e in entries_after:
            print(f"      topic={e['topic']!r}  memory_type={e['memory_type']!r}  updated_at={e['updated_at']}")

        print()
        if result_data.get("ok") and consolidated:
            print("=== PASS ===")
            print(f"dream skin-apply 路径验证通过：非 test_ 租户写入 memory_type='skin' 成功。")
            print(f"整合条目 topic={consolidated[0]['topic']!r}")
            print(f"内容预览: {consolidated[0]['content'][:120]}...")
        else:
            print("=== FAIL ===")
            if not result_data.get("ok"):
                print(f"tool 返回 ok=False: {result_data.get('error')}")
            if not consolidated:
                print("nb_memory_entries 中未找到整合条目（topic='鼻翼黑头趋势整合'）")
            sys.exit(1)

    finally:
        # 清理：删除验证用租户数据（仅清理该 tenant_key，不影响其他数据）
        print()
        print("[cleanup] 删除验证租户数据...")
        async with container.db.acquire() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    "DELETE FROM nb_memory_entries WHERE tenant_key = %s", (tenant_key,)
                )
                await cur.execute(
                    "DELETE FROM nb_tenant_skin_profiles WHERE tenant_key = %s", (tenant_key,)
                )
        print("    cleanup done")
        await container.db.close()


if __name__ == "__main__":
    asyncio.run(main())
