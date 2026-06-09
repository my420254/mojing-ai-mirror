"""量化 ②：静态画像下"每次压缩都注趋势块 + 让 LLM 判 skin"的冗余 update 量。

背景（见对话）：生产压缩阈值小（max_tokens=2200），十几轮就压一次；每次压缩
→ memory_extract → _run_extraction 无条件读 nb_tenant_skin_profiles 算趋势、注块、
让 hook LLM 判 skin 记忆更新。但画像在一次会话内几乎静态（只有新做皮肤分析才新增），
所以连续多次压缩拿到的"权威 severity_timeline"逐字相同 → 怀疑 LLM 反复重写同一条
skin 记忆 = 冗余 update。本脚本把这个变量隔离出来实测。

做法：
  1. 把一个有真实画像的用户（默认 289）画像复制进测试租户，**全程不改**（= 会话内静态）。
  2. 算一次权威趋势，打印 severity_timeline —— 这就是每次压缩都会注入的、逐字相同的块。
  3. 从现有 MEM08 场景里切真实用户轮次拼成 N 个"被压缩丢弃的 chunk"，
     中间插 2 个明显与皮肤无关的纯闲聊 chunk（测"非皮肤压缩是否也触发 skin update"）。
  4. 对同一测试租户**顺序**跑 N 次 _run_extraction（记忆累积、画像静态 = 模拟一次会话压 N 次）。
  5. 每次抽取前后快照 skin 记忆正文，统计：
       - injections      : 注入趋势块的次数（= N，画像非空恒注）
       - skin_judgments  : 让 LLM 判 skin 的次数（= N）
       - skin_writes     : 真的吐出 skin 动作（create/append/update）的次数
       - redundant       : 吐了 skin 动作但正文相对上次**没变**（纯重写）的次数
       - content_changed : 吐了 skin 动作且正文变了（多为加归因文字，severity 数字仍同）的次数
       - spurious        : 在"纯闲聊 chunk"上仍吐 skin 动作的次数

用法（SimpleClaw/，需 .env 的 MYSQL_* + VOLCENGINE_*）：
    .venv/bin/python -m script.runner.measure_skin_redundancy
    .venv/bin/python -m script.runner.measure_skin_redundancy --source 289 --keep
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from datetime import datetime as _dt
from pathlib import Path

import yaml
from dotenv import load_dotenv

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_PROJECT_ROOT))
load_dotenv(_PROJECT_ROOT / ".env")

from simpleclaw.core.messages import AssistantMessage, UserMessage  # noqa: E402

from Mojing.agent.memory_extract import _run_extraction, load_compression_template  # noqa: E402
from Mojing.agent.skin_trend import compute_trends, render_timeline, render_trend_facts  # noqa: E402
from Mojing.config import make_db_kwargs, make_hook_llm_config  # noqa: E402
from Mojing.storage.database import Database  # noqa: E402
from Mojing.storage.skin_profile_repo import SkinProfileRepository  # noqa: E402
from simpleclaw.llm.volcengine import VolcengineLLM  # noqa: E402

_TEST_TENANT = "test_skin_redundancy"
_MEM08 = _PROJECT_ROOT / "script/scenarios/memory/MEM08_acne_7day_tracking_pure_chat.yaml"

# 两段明显与皮肤无关的纯闲聊（测"非皮肤压缩也被注块、也可能触发 skin 改写"）
_CHITCHAT_A = [
    UserMessage(content="对了今天上班好累，开了一下午的会，方案又被打回来重做，烦死了"),
    AssistantMessage(content="听起来今天挺折腾的，先喝口水歇会儿。"),
    UserMessage(content="周末想去爬个山放松一下，你说去香山还是去郊区民宿好"),
    AssistantMessage(content="都不错，看你想热闹还是想清静。"),
]
_CHITCHAT_B = [
    UserMessage(content="我新养了只布偶猫，超级粘人，昨天还把我桌上的杯子打翻了哈哈"),
    AssistantMessage(content="布偶是出了名的黏人，杯子记得收好。"),
    UserMessage(content="最近在追一部剧，每天熬夜看，根本停不下来"),
    AssistantMessage(content="好看也别太熬夜呀。"),
]


def _load_mem08_user_lines() -> list[str]:
    """从 MEM08 场景切真实用户轮次（跳过 scenario_action 占位轮）。"""
    data = yaml.safe_load(_MEM08.read_text(encoding="utf-8"))
    lines: list[str] = []
    for turn in data.get("turns", []):
        if not isinstance(turn, dict):
            continue
        u = turn.get("user")
        if isinstance(u, str) and not u.startswith("[scenario_action]"):
            lines.append(u)
    return lines


def _build_chunks() -> list[tuple[str, list]]:
    """拼 N 个 chunk：每 3 条真实用户轮 + 合成 assistant 应答；中插 2 个纯闲聊 chunk。
    返回 [(label, messages)]，label ∈ {"skin", "chitchat"}。"""
    user_lines = _load_mem08_user_lines()[:18]  # 前 18 条够拼 6 个皮肤 chunk
    skin_chunks: list[list] = []
    for i in range(0, len(user_lines), 3):
        msgs: list = []
        for u in user_lines[i:i + 3]:
            msgs.append(UserMessage(content=u))
            msgs.append(AssistantMessage(content="嗯，我记下了，我们接着看。"))
        skin_chunks.append(msgs)

    # 交错插入闲聊 chunk：skin, skin, CHITCHAT_A, skin, skin, CHITCHAT_B, skin, skin
    chunks: list[tuple[str, list]] = []
    chit = [_CHITCHAT_A, _CHITCHAT_B]
    si = 0
    plan = ["skin", "skin", "chitchat", "skin", "skin", "chitchat", "skin", "skin"]
    ci = 0
    for kind in plan:
        if kind == "skin":
            if si < len(skin_chunks):
                chunks.append(("skin", skin_chunks[si]))
                si += 1
        else:
            chunks.append(("chitchat", chit[ci % len(chit)]))
            ci += 1
    return chunks


async def _copy_profiles(db: Database, source_tenant: str, repo: SkinProfileRepository) -> int:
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
            # 清掉趋势块注入门控的 cursor，保证可重复（Option A 后新增）
            await cur.execute("DELETE FROM nb_tenant_profile_block_meta WHERE tenant_key = %s", (_TEST_TENANT,))


async def _skin_snapshot(db: Database) -> str:
    """当前测试租户所有 skin 记忆的正文拼接（用于判定"是否变化"）。"""
    async with db.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "SELECT topic, description, content FROM nb_memory_entries "
                "WHERE tenant_key = %s AND source = 'main' AND memory_type = 'skin' "
                "ORDER BY topic",
                (_TEST_TENANT,),
            )
            rows = await cur.fetchall()
    return "\n||\n".join(f"{r[0]}|{r[1]}|{r[2]}" for r in rows)


async def run(source_tenant: str, keep: bool) -> int:
    db = Database(**make_db_kwargs())
    await db.connect()
    try:
        await _cleanup(db)
        repo = SkinProfileRepository(db)
        n = await _copy_profiles(db, source_tenant, repo)
        if n == 0:
            print(f"源用户 {source_tenant} 没有画像，换一个（real_user_skin_trend --list）")
            return 1

        seeded = await repo.list_profiles_in_range(_TEST_TENANT, _dt(2000, 1, 1), _dt(2100, 1, 1))
        trends = compute_trends(seeded)

        print("=" * 70)
        print(f"量化②：静态画像下连续压缩的冗余 skin update")
        print(f"源用户={source_tenant} 复制 {n} 行画像 → 测试租户 {_TEST_TENANT}（全程静态）")
        print("=" * 70)
        print("\n[权威趋势块] —— 每次压缩都注入这同一段，severity 数字逐字不变：")
        print(render_trend_facts(trends))
        print("\n[代码维护的逐日时间线（写入 memory content 的应是这个）]：")
        print(render_timeline(trends)[:500])

        chunks = _build_chunks()
        template = load_compression_template()
        hook_llm = VolcengineLLM(make_hook_llm_config())

        print(f"\n模拟一次会话压 {len(chunks)} 次（skin chunk + 交错 2 个纯闲聊 chunk）\n")
        header = f"{'#':>2} {'chunk':<9} {'注块?':<6} {'actions':<31} {'skin?':<6} {'正文变?':<7} 判定"
        print(header)
        print("-" * len(header))

        rows_out: list[dict] = []
        desc_seq: list[str] = []  # 每步 skin description 序列（看是否反复改写同一事实）
        prev_snap = await _skin_snapshot(db)
        for i, (label, msgs) in enumerate(chunks, 1):
            outcome = await _run_extraction(
                llm=hook_llm,
                db=db,
                template=template,
                tenant_key=_TEST_TENANT,
                source="main",
                dropped_messages=msgs,
                skin_profile_repo=repo,
            )
            actions = [
                f"{a.get('action')}:{a.get('memory_type')}"
                for a in outcome.memory_actions
            ]
            skin_emitted = any(
                str(a.get("memory_type") or "").strip() == "skin"
                for a in outcome.memory_actions
            )
            injected = outcome.skin_trends_injected
            curr_snap = await _skin_snapshot(db)
            content_changed = curr_snap != prev_snap
            # 取第一条 skin 记忆的 description 入序列（snapshot 格式 topic|description|content）
            first_desc = curr_snap.split("||")[0].split("|")[1] if curr_snap else ""
            desc_seq.append(f"#{i}[{label}] {first_desc[:80]}")

            if not skin_emitted:
                verdict = "—（未碰 skin）"
            elif not content_changed:
                verdict = "★冗余（重写未变）"
            else:
                verdict = "内容变（加文字/数字仍同）"
            if label == "chitchat" and skin_emitted:
                verdict += " ⚠️非皮肤chunk触发"

            rows_out.append({
                "i": i, "label": label, "skin": skin_emitted, "injected": injected,
                "changed": content_changed, "verdict": verdict,
            })
            print(
                f"{i:>2} {label:<9} {'Y' if injected else 'n':<6} "
                f"{','.join(actions)[:30]:<31} "
                f"{'Y' if skin_emitted else 'n':<6} "
                f"{'Y' if content_changed else 'n':<7} {verdict}"
            )
            prev_snap = curr_snap

        # 汇总
        N = len(chunks)
        injections = sum(1 for r in rows_out if r["injected"])
        skin_writes = sum(1 for r in rows_out if r["skin"])
        block_driven = sum(1 for r in rows_out if r["skin"] and r["injected"])
        convo_driven = sum(1 for r in rows_out if r["skin"] and not r["injected"])
        spurious = sum(1 for r in rows_out if r["label"] == "chitchat" and r["skin"])

        print("\n" + "=" * 70)
        print("汇总（Option A 门控生效）：")
        print(f"  压缩次数 / 让LLM判skin次数               : {N} / {N}")
        print(f"  **实际注入趋势块的压缩次数**             : {injections}/{N}  （门控前应为 {N}/{N}）")
        print(f"  实际吐出 skin 动作的压缩次数              : {skin_writes}/{N}")
        print(f"    ├─ 趋势块驱动（注了块才写）            : {block_driven}")
        print(f"    └─ 对话驱动（没注块、靠对话新信息）     : {convo_driven}  （= 合理的新口述肤况）")
        print(f"  ⚠️ 纯闲聊 chunk 也触发 skin 动作的次数     : {spurious}")
        print("=" * 70)
        print("\n[每步 skin description 序列] —— severity 由代码供应恒同，看文字是否在反复重排：")
        for line in desc_seq:
            print("  " + line)
        return 0
    finally:
        if not keep:
            await _cleanup(db)
            print(f"\n（已清理测试租户 {_TEST_TENANT}）")
        else:
            print(f"\n（--keep：保留 {_TEST_TENANT}，记得手动清）")
        await db.close()


def main() -> None:
    p = argparse.ArgumentParser(description="量化静态画像下连续压缩的冗余 skin update")
    p.add_argument("--source", default="289", help="复制画像的真实用户 tenant（默认 289）")
    p.add_argument("--keep", action="store_true")
    args = p.parse_args()
    raise SystemExit(asyncio.run(run(args.source, args.keep)))


if __name__ == "__main__":
    main()
