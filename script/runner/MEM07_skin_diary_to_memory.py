"""MEM07 — 真实肌肤日记 → 记忆抽取 → 能否正确拿到 skin memory（端到端）。

和 MEM01-06 的 YAML 场景不同，这是个**脚本**：进程内 runner 短对话触发不了压缩，
所以这里直接驱动真实抽取链路，验证"皮肤趋势能否被抽成 memory 并被主 agent 拿到"。

流程：
  1. 选一个有肌肤日记的真实用户（默认 289），读他的真实皮肤画像（只读）。
  2. 把这些画像复制进一个一次性测试租户 test_mem07_*（不污染真实用户）。
  3. 喂一段"聊黑头/护肤"的对话，调真实记忆抽取器 _run_extraction（真实 hook LLM）：
     代码先把画像算出的趋势事实注入 prompt，LLM 维护 skin 记忆，数字护栏校验。
  4. 验证：nb_memory_entries 里出现 memory_type='skin' 条目；MySQLMemory.retrieve
     能拿到且置顶（不被闲聊挤掉）；正文是代码供的时间线。
  5. 清理测试租户数据。

用法（SimpleClaw/ 目录，需 .env 的 MYSQL_* + VOLCENGINE_* ）：
    .venv/bin/python script/runner/MEM07_skin_diary_to_memory.py
    .venv/bin/python script/runner/MEM07_skin_diary_to_memory.py --source 299 --keep
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

from dotenv import load_dotenv

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_PROJECT_ROOT))
load_dotenv(_PROJECT_ROOT / ".env")

from simpleclaw.core.messages import AssistantMessage, UserMessage  # noqa: E402

from Mojing.agent.memory_extract import _run_extraction, load_compression_template  # noqa: E402
from Mojing.agent.skin_trend import compute_trends, render_trend_facts  # noqa: E402
from Mojing.config import make_db_kwargs, make_hook_llm_config  # noqa: E402
from Mojing.storage.database import Database  # noqa: E402
from Mojing.storage.memory_repo import MySQLMemory  # noqa: E402
from Mojing.storage.skin_profile_repo import SkinProfileRepository  # noqa: E402
from simpleclaw.llm.volcengine import VolcengineLLM  # noqa: E402

_TEST_TENANT = "test_mem07_diary_to_memory"
_FROM = "2000-01-01 00:00:00"
_TO = "2100-01-01 00:00:00"

# 一段明显涉及皮肤的对话，给抽取器素材（趋势事实由代码从画像注入，不靠这段话出数）
_CHUNK = [
    UserMessage(content="我最近一直在用水杨酸洁面，感觉鼻子黑头老是反反复复，你帮我看看这段时间到底有没有变化"),
    AssistantMessage(content="我看了你这段时间的记录，鼻子黑头确实有起伏，我们一起捋一下。"),
    UserMessage(content="那我接下来还要继续用水杨酸吗？下次记得帮我接着这个对比一下变化"),
    AssistantMessage(content="可以继续观察，我会记着帮你对比。"),
]


async def _copy_profiles(db: Database, source_tenant: str, repo: SkinProfileRepository) -> int:
    """把真实用户画像复制进测试租户（逐行 INSERT，列动态取自源行）。"""
    from datetime import datetime as _dt

    rows = await repo.list_profiles_in_range(source_tenant, _dt(2000, 1, 1), _dt(2100, 1, 1))
    if not rows:
        return 0
    async with db.acquire() as conn:
        async with conn.cursor() as cur:
            for row in rows:
                data = {k: v for k, v in row.items() if k != "profile_id"}
                data["tenant_key"] = _TEST_TENANT
                cols = list(data.keys())
                placeholders = ", ".join(["%s"] * len(cols))
                await cur.execute(
                    f"INSERT INTO nb_tenant_skin_profiles ({', '.join(cols)}) VALUES ({placeholders})",
                    tuple(data[c] for c in cols),
                )
    return len(rows)


async def _cleanup(db: Database) -> None:
    async with db.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute("DELETE FROM nb_tenant_skin_profiles WHERE tenant_key = %s", (_TEST_TENANT,))
            await cur.execute("DELETE FROM nb_memory_entries WHERE tenant_key = %s", (_TEST_TENANT,))


async def _dump_entries(db: Database) -> list[dict]:
    async with db.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "SELECT topic, memory_type, description, content FROM nb_memory_entries "
                "WHERE tenant_key = %s AND source = 'main'",
                (_TEST_TENANT,),
            )
            cols = [c[0] for c in cur.description]
            return [dict(zip(cols, r)) for r in await cur.fetchall()]


async def run(source_tenant: str, keep: bool) -> int:
    db = Database(**make_db_kwargs())
    await db.connect()
    ok = False
    try:
        await _cleanup(db)  # 幂等：清掉上次残留
        repo = SkinProfileRepository(db)

        n = await _copy_profiles(db, source_tenant, repo)
        if n == 0:
            print(f"源用户 {source_tenant} 没有画像，换一个（见 real_user_skin_trend --list）")
            return 1

        # 代码算的权威趋势（用于人工对照抽取结果）
        from datetime import datetime as _dt
        seeded = await repo.list_profiles_in_range(_TEST_TENANT, _dt(2000, 1, 1), _dt(2100, 1, 1))
        trends = compute_trends(seeded)

        print("=" * 64)
        print(f"MEM07：真实肌肤日记 → 记忆抽取 → 拿到 skin memory")
        print(f"源用户={source_tenant}  复制 {n} 行画像 → 测试租户 {_TEST_TENANT}")
        print("=" * 64)
        print("\n[A] 代码算出的权威趋势事实（会被注入抽取 prompt）：")
        print(render_trend_facts(trends))

        # 真实抽取：hook LLM + 注入趋势事实 + 数字护栏
        hook_llm = VolcengineLLM(make_hook_llm_config())
        print("\n[B] 调真实记忆抽取器（hook LLM）...")
        outcome = await _run_extraction(
            llm=hook_llm,
            db=db,
            template=load_compression_template(),
            tenant_key=_TEST_TENANT,
            source="main",
            dropped_messages=_CHUNK,
            skin_profile_repo=repo,
        )
        print(f"    抽取动作：{[a.get('action') for a in outcome.memory_actions]}")
        print(f"    护栏审计：{outcome.guardrail}")

        # 验证 1：库里有 memory_type='skin' 条目
        entries = await _dump_entries(db)
        skin_entries = [e for e in entries if e["memory_type"] == "skin"]
        print(f"\n[C] nb_memory_entries（{len(entries)} 条，其中 skin {len(skin_entries)} 条）：")
        for e in entries:
            print(f"    [{e['memory_type']}] {e['topic']} — {e['description'][:50]}")

        # 验证 2：主 agent 视角 retrieve，skin 是否拿到且置顶
        items = await MySQLMemory(db, _TEST_TENANT, source="main").retrieve(top_k=20)
        print(f"\n[D] 主 agent retrieve 到 {len(items)} 条，索引顺序（skin 应置顶）：")
        for i, it in enumerate(items):
            print(f"    {i + 1}. {it.key} — {it.description[:50]}")

        # 验证 3：skin 条目正文是代码供的时间线（含趋势日期）
        verdicts = []
        cond_exists = len(skin_entries) >= 1
        verdicts.append(("库里有 skin 记忆", cond_exists))
        cond_retrieved = any(
            any(it.key == e["topic"] for e in skin_entries) for it in items
        )
        verdicts.append(("retrieve 能拿到 skin 记忆", cond_retrieved))
        cond_pinned = bool(items) and any(it.key == e["topic"] for e in skin_entries for it in [items[0]])
        verdicts.append(("skin 记忆置顶（索引第 1 条）", cond_pinned))
        if skin_entries:
            print(f"\n[E] skin 记忆正文（应是代码供的时间线，数字来自画像）：")
            print("    " + skin_entries[0]["content"][:600].replace("\n", "\n    "))

        print("\n" + "=" * 64)
        for name, passed in verdicts:
            print(f"  [{'PASS' if passed else 'FAIL'}] {name}")
        ok = all(p for _, p in verdicts)
        print(f"  => {'PASS' if ok else 'FAIL'}")
        print("=" * 64)
        return 0 if ok else 1
    finally:
        if not keep:
            await _cleanup(db)
            print(f"\n（已清理测试租户 {_TEST_TENANT} 的画像与记忆）")
        else:
            print(f"\n（--keep：保留测试租户 {_TEST_TENANT} 数据，记得手动清）")
        await db.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="MEM07 真实肌肤日记→记忆抽取端到端验证")
    parser.add_argument("--source", default="289", help="复制画像的真实用户 tenant（默认 289）")
    parser.add_argument("--keep", action="store_true", help="保留测试数据不清理")
    args = parser.parse_args()
    raise SystemExit(asyncio.run(run(args.source, args.keep)))


if __name__ == "__main__":
    main()
