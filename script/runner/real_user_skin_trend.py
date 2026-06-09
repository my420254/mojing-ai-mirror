"""在线上真实数据上跑皮肤趋势计算器。

用现有用户的 nb_tenant_skin_profiles 历史行，调真实仓库方法
SkinProfileRepository.list_profiles_in_range + Mojing.agent.skin_trend 算趋势，
并列出该用户的肌肤日记（nb_skin_diary_results），人工核对趋势是否合理。

用法（从 SimpleClaw/ 目录）：
    # 列出有 >=3 个画像天 且 有肌肤日记 的候选用户
    .venv/bin/python -m script.runner.real_user_skin_trend --list

    # 跑指定用户（默认 289，画像最丰富）
    .venv/bin/python -m script.runner.real_user_skin_trend --tenant 289

需要 .env 里的 MYSQL_* 配置（线上库）。只读，不写任何数据。
"""

from __future__ import annotations

import argparse
import asyncio
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv

# 先加载 .env，再 import 依赖 os.environ 的项目配置
_PROJECT_ROOT = Path(__file__).resolve().parents[2]
load_dotenv(_PROJECT_ROOT / ".env")

from Mojing.agent.skin_trend import compute_trends, render_timeline, render_trend_facts
from Mojing.config import make_db_kwargs
from Mojing.storage.database import Database
from Mojing.storage.skin_profile_repo import SkinProfileRepository

# 取全量历史的宽边界（list_profiles_in_range 用 created_at >= start AND < end）
_WINDOW_START = datetime(2000, 1, 1)
_WINDOW_END = datetime(2100, 1, 1)


async def _list_candidates(db: Database) -> None:
    """列出画像跨天多、且有肌肤日记的候选用户。

    两表 tenant_key 的 collation 不一致，跨表 JOIN 会报 collation 错；
    故分两次查询，在 Python 里按 tenant_key 合并。
    """
    async with db.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                """
                SELECT tenant_key, COUNT(*) AS profiles,
                       COUNT(DISTINCT DATE(created_at)) AS prof_days,
                       MIN(created_at) AS fst, MAX(created_at) AS lst
                FROM nb_tenant_skin_profiles
                GROUP BY tenant_key
                HAVING prof_days >= 3
                """,
            )
            prof = {str(r[0]): r for r in await cur.fetchall()}
            await cur.execute(
                "SELECT tenant_key, COUNT(*) FROM nb_skin_diary_results GROUP BY tenant_key"
            )
            diaries = {str(r[0]): r[1] for r in await cur.fetchall()}

    candidates = [
        (tk, r[1], r[2], diaries[tk], r[3], r[4])
        for tk, r in prof.items()
        if diaries.get(tk, 0) >= 1
    ]
    candidates.sort(key=lambda c: (c[2], c[1]), reverse=True)

    print("候选用户（画像>=3天 且 有肌肤日记）：")
    print(f"{'tenant':<14}{'画像数':>6}{'画像天':>7}{'日记数':>7}   时间范围")
    for tk, profiles, prof_days, ndiaries, fst, lst in candidates[:20]:
        print(f"{tk:<14}{profiles:>6}{prof_days:>7}{ndiaries:>7}   {fst:%Y-%m-%d} ~ {lst:%Y-%m-%d}")


async def _fetch_diaries(db: Database, tenant_key: str) -> list[dict]:
    """读该用户的肌肤日记（列名运行时探测，兼容 schema 变化）。"""
    async with db.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                """
                SELECT * FROM nb_skin_diary_results
                WHERE tenant_key = %s ORDER BY created_at
                """,
                (tenant_key,),
            )
            rows = await cur.fetchall()
            cols = [c[0] for c in cur.description] if cur.description else []
    return [dict(zip(cols, row)) for row in rows]


def _diary_line(d: dict) -> str:
    created = d.get("created_at")
    when = created.strftime("%Y-%m-%d %H:%M") if hasattr(created, "strftime") else str(created)
    # 不同 schema 下日记正文字段名不固定，挑第一个像摘要的非空文本字段
    for key in ("summary", "state", "overall_state", "content", "diary_text", "result_text"):
        val = d.get(key)
        if val:
            text = str(val).replace("\n", " ")
            return f"  {when} | {key}={text[:80]}"
    return f"  {when} | (字段: {', '.join(k for k in d if k not in ('tenant_key',))[:120]})"


async def run(tenant_key: str) -> int:
    db = Database(**make_db_kwargs())
    await db.connect()
    try:
        repo = SkinProfileRepository(db)
        profiles = await repo.list_profiles_in_range(tenant_key, _WINDOW_START, _WINDOW_END)
        if not profiles:
            print(f"用户 {tenant_key} 没有皮肤画像记录。用 --list 看有哪些候选用户。")
            return 1

        trends = compute_trends(profiles)
        diaries = await _fetch_diaries(db, tenant_key)

        dates = sorted({p["created_at"] for p in profiles if p.get("created_at")})
        print("=" * 60)
        print(f"真实用户皮肤趋势报告  ·  tenant={tenant_key}")
        print("=" * 60)
        print(f"皮肤画像：{len(profiles)} 行，"
              f"{dates[0]:%Y-%m-%d} ~ {dates[-1]:%Y-%m-%d}")
        print(f"肌肤日记：{len(diaries)} 篇")
        print(f"算出趋势：{len(trends)} 条 (concern × region)\n")

        print("--- 趋势事实（render_trend_facts，喂给主 agent 的内容）---")
        print(render_trend_facts(trends))

        # 只对"有变化/多点"的趋势展示逐日时间线，避免一堆"仅一次记录"刷屏
        multi = [t for t in trends if len(t.points) >= 2]
        if multi:
            print("\n--- 逐日时间线（render_timeline，多点趋势）---")
            print(render_timeline(multi))

        if diaries:
            print("\n--- 肌肤日记（按时间）---")
            for d in diaries:
                print(_diary_line(d))
        return 0
    finally:
        await db.close()


async def _amain(args: argparse.Namespace) -> int:
    if args.list:
        db = Database(**make_db_kwargs())
        await db.connect()
        try:
            await _list_candidates(db)
        finally:
            await db.close()
        return 0
    return await run(args.tenant)


def main() -> None:
    parser = argparse.ArgumentParser(description="在真实数据上跑皮肤趋势计算器")
    parser.add_argument("--tenant", default="289", help="用户 tenant_key（默认 289）")
    parser.add_argument("--list", action="store_true", help="列出候选用户后退出")
    args = parser.parse_args()
    raise SystemExit(asyncio.run(_amain(args)))


if __name__ == "__main__":
    main()
