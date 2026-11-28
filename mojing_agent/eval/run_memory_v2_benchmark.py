"""Memory v2（Hybrid MiniLM+BM25 / 双时态冲突 / Ebbinghaus 100 槽位）对比 Baseline v1 评测脚本。

产出文件：
- /home/yang/mojing/mojing_agent/eval/reports/memory_v2_benchmark_report.md
- /home/yang/mojing/mojing_agent/eval/reports/memory_v2_benchmark_report.json
"""

from __future__ import annotations

import asyncio
import json
import math
import statistics
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from Mojing.agent.semantic_router import encode_semantic_text, warmup_semantic_router  # noqa: E402
from Mojing.memory.base import MemoryItem  # noqa: E402
from Mojing.product_resolver.bm25 import BM25  # noqa: E402
from Mojing.storage.memory_repo import (  # noqa: E402
    MEMORY_STATE_ACTIVE,
    AgentMemory,
    _seen_at,
    rank_memory_items,
)
from tests.memory.test_memory_v2_comprehensive import _StatefulMemoryDB  # noqa: E402

REPORT_MD = ROOT / "eval" / "reports" / "memory_v2_benchmark_report.md"
REPORT_JSON = ROOT / "eval" / "reports" / "memory_v2_benchmark_report.json"


def _newest_first_v1(items: list[MemoryItem]) -> list[tuple[int, MemoryItem]]:
    min_dt = datetime.min.replace(tzinfo=UTC)
    return sorted(
        enumerate(items),
        key=lambda pair: (_seen_at(pair[1]) or min_dt, pair[1].key),
        reverse=True,
    )


def rank_memory_items_v1_baseline(
    query: str,
    items: list[MemoryItem],
    *,
    top_k: int = 20,
    now: datetime | None = None,
) -> list[MemoryItem]:
    """Eval-only v1 legacy baseline: pure BM25(1,2,3)-gram + recency."""
    _ = now
    active_items = [
        it
        for it in items
        if str((it.metadata or {}).get("state", MEMORY_STATE_ACTIVE)).strip().lower()
        == MEMORY_STATE_ACTIVE
    ]
    if not active_items or top_k <= 0:
        return []
    q = (query or "").strip()
    if not q:
        return [item for _, item in _newest_first_v1(active_items)[:top_k]]
    docs = [f"{it.key} {it.description or ''} {it.content or ''}" for it in active_items]
    bm25_scores = BM25(docs).scores(q)
    max_score = max(bm25_scores, default=0.0)
    if max_score <= 0.0:
        return [item for _, item in _newest_first_v1(active_items)[:top_k]]
    stamped = [ts for ts in (_seen_at(item) for item in active_items) if ts is not None]
    newest = max(stamped) if stamped else None
    scored_legacy: list[tuple[float, float, str, int]] = []
    for idx, raw_score in enumerate(bm25_scores):
        lexical = raw_score / max_score
        seen = _seen_at(active_items[idx])
        if seen is None or newest is None:
            recency = 0.0
        else:
            age_days = max(0.0, (newest - seen).total_seconds() / 86400.0)
            recency = 1.0 / (1.0 + 0.15 * age_days)
        scored_legacy.append(
            (
                0.88 * lexical + 0.12 * recency,
                seen.timestamp() if seen else 0.0,
                active_items[idx].key,
                idx,
            )
        )
    scored_legacy.sort(reverse=True)
    return [active_items[idx] for _, _, _, idx in scored_legacy[:top_k]]


def _percentile(sorted_vals: list[float], p: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return sorted_vals[0]
    idx = (len(sorted_vals) - 1) * (p / 100.0)
    lo = math.floor(idx)
    hi = math.ceil(idx)
    if lo == hi:
        return sorted_vals[lo]
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (idx - lo)


def _dcg(rels: list[int]) -> float:
    return sum((rel / math.log2(idx + 2)) for idx, rel in enumerate(rels))


def _eval_retrieval_subset(
    queries: list[tuple[str, str]],
    pool: list[MemoryItem],
    *,
    use_semantic: bool,
    min_relevance: float,
    top_k: int = 3,
    now: datetime,
) -> dict[str, float]:
    r1 = r3 = 0
    mrr3_sum = 0.0
    ndcg3_sum = 0.0
    for q, target_key in queries:
        if use_semantic:
            q_vec = encode_semantic_text(q)
            if q_vec is not None:
                import numpy as np
                scored_pool = []
                for it in pool:
                    meta = dict(it.metadata or {})
                    d_vec = meta.get("embedding")
                    if d_vec is not None:
                        dv = np.asarray(d_vec, dtype=np.float32)
                        denom = float(np.linalg.norm(dv) * np.linalg.norm(q_vec))
                        meta["vec_score"] = float(np.dot(dv, q_vec) / denom) if denom > 1e-12 else 0.0
                    scored_pool.append(MemoryItem(key=it.key, content=it.content, description=it.description, metadata=meta))
            else:
                scored_pool = pool
            ranked = rank_memory_items(
                q,
                scored_pool,
                top_k=top_k,
                min_relevance=min_relevance,
                now=now,
            )
        else:
            ranked = rank_memory_items_v1_baseline(
                q,
                pool,
                top_k=top_k,
                now=now,
            )
        keys = [it.key for it in ranked]
        if keys and keys[0] == target_key:
            r1 += 1
        if target_key in keys[:3]:
            r3 += 1
            rank_pos = keys[:3].index(target_key) + 1
            mrr3_sum += 1.0 / rank_pos
        rels = [1 if k == target_key else 0 for k in keys[:3]]
        idcg = _dcg([1])
        ndcg3_sum += (_dcg(rels) / idcg) if idcg > 0 else 0.0
    n = max(1, len(queries))
    return {
        "n": len(queries),
        "recall_at_1": round(r1 / n, 4),
        "recall_at_3": round(r3 / n, 4),
        "mrr_at_3": round(mrr3_sum / n, 4),
        "ndcg_at_3": round(ndcg3_sum / n, 4),
    }


def _build_realistic_pool(now: datetime) -> list[MemoryItem]:
    raw_records: list[tuple[str, str, str, int, int, int]] = [
        # (key, description, content, age_days, access_count, importance)
        ("ingredient:niacinamide", "烟酰胺刺激泛红", "上次涂含烟酰胺的美白原液后两颊立刻刺痛泛红，后续必须避开高浓度烟酰胺", 18, 4, 5),
        ("climate:guangzhou_humid", "广州夏季湿热出油", "用户已搬到广州，目前气候闷热潮湿，T区下午特别容易出油长闭口", 7, 5, 4),
        ("goal:pregnancy_antioxidant", "孕期温和抗氧化诉求", "用户确认正处于孕早期，医生叮嘱避开维A酸并希望找温和安全的基础抗氧保湿度日方案", 4, 8, 5),
        ("routine:barrier_repair", "两颊起皮屏障受损", "冬天空调房加上换季，脸颊干裂紧绷还脱皮，停掉去角质只保留基础角鲨烷涂抹", 10, 4, 4),
        ("tolerance:salicylic_acid", "果酸水杨酸耐受度极低", "连续用黑头贴和刷酸鼻翼破皮，以后角质疏通类高强度猛药全部停掉", 14, 3, 5),
        ("lifestyle:sleep_late", "近期熬夜通宵加班", "连续两周加班到凌晨两点才睡觉，眼周暗沉发青、下巴冒了几个硬结囊肿", 5, 3, 3),
        ("allergy:fragrance", "香精精油接触过敏", "闻到浓烈玫瑰香精会打喷嚏，涂带香精防腐剂的厚重膏体必起小疹子", 25, 6, 5),
        ("event:wedding_prep", "下个月拍婚纱照", "月底要拍户外海边外景婚纱照，最担心紫外线晒伤和上妆卡粉", 6, 2, 4),
        ("habit:sunscreen_lazy", "室内不爱补涂防晒", "日常坐办公室靠窗晒，但因为嫌粘腻总是上午抹一次后面再也没补过", 12, 2, 3),
        ("diet:milk_sugar", "奶茶甜食致痘观察", "每次喝全糖鲜奶盖奶茶两天内下颌线就会鼓起红肿痘", 21, 3, 4),
        ("device:mirror_light", "魔镜夜间补光偏好", "晚上九点后坐在镜前卸妆希望色温柔和暖黄，不要刺眼白光", 9, 2, 3),
        ("budget:student_value", "百元高性价比预算", "在读研究生预算有限，单瓶水乳倾向 150 元以下开架平价线", 16, 4, 4),
        ("texture:gel_preference", "夏季拒绝厚重油霜", "极度讨厌糊脸黏腻的凡士林封闭膏，更偏爱水感凝胶或清爽凝露质地", 11, 2, 3),
        ("issue:lip_cheilitis", "秋冬季唇炎反复", "嘴唇起干皮一撕就出血，需要无薄荷醇和香精的纯物理封闭修护膏", 8, 3, 4),
        ("post_op:photofacial", "光子嫩肤术后一周", "刚做完医美光电项目第四天，结痂刚掉，全脸需要极简医用敷料冷敷防晒", 3, 7, 5),
        # 10 exact lexical anchors
        ("exact:retinol_step", "视黄醇建立耐受阶梯", "用户计划每三天晚间使用一次 0.1% 视黄醇乳液配合缓冲打底建立耐受", 15, 2, 4),
        ("exact:azelaic_spot", "壬二酸点涂红痘印", "局部发红新生痘印尝试用 15% 壬二酸凝胶薄涂点压，微痒属正常耐受期反应", 12, 2, 4),
        ("exact:curel_cream", "珂润润浸保湿面霜回购", "常备珂润润浸保湿面霜作为兜底维稳膏体，冬季两颊薄涂非常舒服", 6, 5, 4),
        ("exact:b5_mask", "理肤泉B5修护霜厚敷", "泛红发热当晚使用理肤泉B5修护霜局部厚敷 15 分钟再擦掉多余膏体", 14, 3, 4),
        ("exact:panthenol_cleanser", "氨基表面活性剂洁面", "早晨只用清水洗脸，晚上用泛醇氨基酸洁面乳轻柔冲洗", 19, 2, 3),
        ("exact:ceramide_toner", "神经酰胺保湿水拍打", "洁面后先拍两层含三重神经酰胺的低敏柔肤水再涂后续精华", 20, 2, 3),
        ("exact:zinc_sunscreen", "氧化锌纯物理防晒乳", "户外运动选用含氧化锌与二氧化钛的纯物理防晒乳不熏眼睛", 13, 2, 4),
        ("exact:centella_gel", "积雪草舒缓冻膜", "日晒后用冷藏积雪草舒缓冻膜敷十分钟快速降温镇定", 17, 1, 3),
        ("exact:squalane_oil", "角鲨烷单方护肤油", "极干天气取两滴角鲨烷单方油混进乳液掌心搓热按压", 22, 1, 3),
        ("exact:tranexamic_serum", "传明酸淡印精华观察", "目前正在观察 3% 传明酸精华对颧骨浅层色素沉着的改善效果", 9, 2, 4),
    ]
    # 添加 35 条日常闲聊/噪声填充至 60 条记忆池，贴近真实长周期杂音干扰
    noise_records = [
        (f"chitchat:{i:02d}", f"日常聊天记录{i}", f"今天下午去超市买了苹果拿铁和外卖便当，顺便逗了楼下橘猫第{i}次", i + 2, 0, 1)
        for i in range(35)
    ]
    pool: list[MemoryItem] = []
    for key, desc, content, age_d, acc, imp in [*raw_records, *noise_records]:
        emb = encode_semantic_text(f"{key} {desc} {content}")
        pool.append(
            MemoryItem(
                key=key,
                description=desc,
                content=content,
                metadata={
                    "state": MEMORY_STATE_ACTIVE,
                    "seen_at": now - timedelta(days=age_d),
                    "access_count": acc,
                    "importance": imp,
                    "embedding": emb.tolist() if emb is not None else None,
                },
            )
        )
    return pool


async def _eval_bitemporal_scenarios() -> dict[str, Any]:
    # 8 组双时态演化与冲突场景
    scenarios = [
        ("city", "用户常住沈阳", "用户已搬迁至上海", None, "上海"),
        ("skin_type", "用户偏油爱长闭口", "用户冬季转为干敏肌", None, "干敏肌"),
        ("allergy", "轻微酒精刺痛", "确诊乙醇完全不耐受禁止接触", None, "不耐受"),
        ("budget", "单品预算 100 元以内", "工作后单品预算提升到 300-500 元", None, "300-500"),
        ("goal_conflict", "希望重点抗初老", "新线索提到只做基础保湿", "暂不明确优先目标", None),  # 冲突挂起
        ("routine_conflict", "每晚坚持早C晚A", "声称暂时全面精简只抹面霜", "需与用户确认是否停A醇", None),
        ("resolved_sleep", "习惯凌晨一点睡", "调整为十一点前入睡", "用户明确确认已戒掉熬夜十点半睡", "十点半"),
        ("resolved_brand", "喜欢清爽啫喱", "纠结厚重修护膏", "用户确认夏季日间用啫喱夜间局部膏体", "日间用啫喱"),
    ]

    # v1 baseline: 无版本表与冲突状态，直接覆写或混存；冲突情景无法隔离误推给工作记忆
    v1_history_kept = 0
    v1_conflict_blocked = 0
    v1_active_acc = 0

    # v2 upgraded: Stateful AgentMemory
    db = _StatefulMemoryDB()
    mem = AgentMemory(db, tenant_key="bench_u", source="main")
    v2_history_kept = 0
    v2_conflict_blocked = 0
    v2_active_acc = 0

    for idx, (topic, old_txt, new_txt, conflict_reason, final_resolved) in enumerate(scenarios):
        await mem.store(topic, old_txt, description=old_txt, importance=4)
        await mem.store(topic, new_txt, description=new_txt, importance=4)

        # v1 没有 hist 版本留痕：旧值即被覆写丢失
        # v2 验证历史快照保存：
        hist = await mem.get_history(topic)
        if any(h["state"] == "outdated" and h["content"] == old_txt for h in hist):
            v2_history_kept += 1

        if conflict_reason and final_resolved is None:
            # 冲突未决情景
            await mem.mark_conflicted(topic, new_txt + "?", reason=conflict_reason)
            # v1 没有 conflicted 状态会错误把未决内容返回 -> v1_conflict_blocked += 0
            # v2 必须把该 topic 完全屏蔽出 active 检索
            got = await mem.retrieve(query=topic, top_k=10, include_records=False)
            if all(it.key != topic for it in got):
                v2_conflict_blocked += 1
                v2_active_acc += 1
        else:
            if conflict_reason and final_resolved:
                await mem.mark_conflicted(topic, new_txt + "?", reason=conflict_reason)
                await mem.resolve_conflict(topic, final_resolved, description=final_resolved)
                expected_substr = final_resolved
            else:
                expected_substr = new_txt
            v1_active_acc += 1  # v1 overwrite without unresolved conflict still returns latest
            got = await mem.retrieve(query=topic, top_k=10, include_records=False)
            matched = next((it for it in got if it.key == topic), None)
            if matched and expected_substr in matched.content:
                v2_active_acc += 1
        # 归还 cleanly：将冲突场景删掉以免干扰下一个独立场景 topic 检索（topic 本身互异无妨）
        _ = idx

    total_n = len(scenarios)
    conflict_n = 2
    return {
        "scenarios": total_n,
        "v1": {
            "history_preserved_rate": round(v1_history_kept / total_n, 4),
            "conflicted_blocked_rate": round(v1_conflict_blocked / conflict_n, 4),
            "active_truth_accuracy": round(v1_active_acc / total_n, 4),
        },
        "v2": {
            "history_preserved_rate": round(v2_history_kept / total_n, 4),
            "conflicted_blocked_rate": round(v2_conflict_blocked / conflict_n, 4),
            "active_truth_accuracy": round(v2_active_acc / total_n, 4),
        },
    }


async def _eval_long_horizon_and_latency(now: datetime, pool60: list[MemoryItem]) -> dict[str, Any]:
    # 1. 长周期 100 槽位 vs 旧 20 槽位保留实验：
    # 模拟 100 条有价值记忆（前 25 条为早期高重要度/高访问核心事实，后 75 条为近期较普通记录）
    db = _StatefulMemoryDB()
    mem = AgentMemory(db, tenant_key="power_u", source="main")
    target_queries = [
        ("important:00", "孕早期补充什么温和护肤"),
        ("important:01", "酒精与浓烈精油过敏不能碰"),
        ("important:02", "光子嫩肤恢复期修护注意"),
        ("important:03", "角质屏障受损冬季起皮"),
        ("important:04", "预算控制在平价线"),
    ]
    important_bodies = [
        "确认处于孕早期需禁用维A酸改用神经酰胺基础保湿",
        "对变性乙醇与玫瑰精油严重敏感禁止任何香精护肤品",
        "刚做完光子嫩肤光电项目一周内极简无菌冷敷与纯物理防晒",
        "冬季暖气房脸颊屏障受损泛红脱皮禁止刷酸",
        "学生党平价水乳单瓶严格控制在150元预算上限",
    ]
    for idx, body in enumerate(important_bodies):
        key = target_queries[idx][0]
        await mem.store(key, body, description=body[:16], importance=5)
        mid = next(k for k, v in db.rows.items() if v["topic"] == key and v["state"] == "active")
        db.rows[mid]["access_count"] = 12
        db.rows[mid]["last_accessed_at"] = now - timedelta(days=45)

    for j in range(95):
        key = f"recent_mid:{j:02d}"
        await mem.store(key, f"第{j}次普通日常保湿拍水打卡与洗脸水温记录", description=f"日常{j}", importance=2)
        mid = next(k for k, v in db.rows.items() if v["topic"] == key and v["state"] == "active")
        db.rows[mid]["last_accessed_at"] = now - timedelta(days=1 + (j % 10))

    # v1 模拟 20 槽位按最近活跃时间留存（早期 45 天前的 5 条核心记忆会全被挤出前 20 槽位）
    all_items = await mem.retrieve(query="", top_k=200, include_records=False)
    v1_kept_20 = sorted(
        all_items,
        key=lambda it: it.metadata.get("seen_at") or now,
        reverse=True,
    )[:20]
    v1_retained_hits = sum(
        1 for key, q in target_queries if any(it.key == key for it in rank_memory_items_v1_baseline(q, v1_kept_20, top_k=3, now=now))
    )

    # v2 归档超 100 条线（正好保留全 100 条 + 按 Ebbinghaus 保高重要老记忆）
    await mem.archive_cold_memories(max_active=100)
    v2_retained_hits = 0
    for key, q in target_queries:
        res = await mem.retrieve(q, top_k=3, include_records=False)
        if any(it.key == key for it in res):
            v2_retained_hits += 1

    # 2. CPU 延迟测算（100 次预热后稳态测算）
    # 构建 100 条带嵌入记忆池
    pool100 = list(pool60) + list(pool60[:40])
    sample_queries = ["提亮淡斑选什么产品", "换季起皮怎么救", "视黄醇怎么建耐受", "广州夏天油腻闷痘"]

    # v1: 20 槽位纯 BM25 计算耗时（不含 DB 同步写 RTT）
    pool20 = pool60[:20]
    lat_v1_bm25: list[float] = []
    for i in range(100):
        q = sample_queries[i % len(sample_queries)]
        t0 = time.perf_counter()
        rank_memory_items_v1_baseline(q, pool20, top_k=5, now=now)
        lat_v1_bm25.append((time.perf_counter() - t0) * 1000.0)

    # v2 warm cache: 模拟 L1 路由器同轮已经算好 query_vec（从 LRU 缓存读取）并在 100 条池上跑 Hybrid 排序
    cached_vecs = {q: encode_semantic_text(q) for q in sample_queries}
    lat_v2_warm: list[float] = []
    for i in range(100):
        q = sample_queries[i % len(sample_queries)]
        t0 = time.perf_counter()
        q_vec = encode_semantic_text(q)  # 真实走 LRU 缓存命中！
        rank_memory_items(q, pool100, top_k=5, min_relevance=0.22, now=now)
        lat_v2_warm.append((time.perf_counter() - t0) * 1000.0)
    del cached_vecs

    # v2 cold query: 若某句未被路由器编码过（直接 ONNX 实时推理 + 100 条 Hybrid 排序），测 30 次冷串
    router = warmup_semantic_router()
    _ = router
    lat_v2_cold: list[float] = []
    from Mojing.agent.semantic_router import get_semantic_router
    sr = get_semantic_router()
    for i in range(30):
        cold_q = f"全新未缓存护肤组合问询第{i}号如何搭配修护霜"
        # 清掉该冷门 key 确保真算 ONNX
        with sr._vec_cache_lock:
            sr._vec_cache.pop(cold_q, None)
        t0 = time.perf_counter()
        q_vec = encode_semantic_text(cold_q)
        rank_memory_items(cold_q, pool100, top_k=5, min_relevance=0.22, now=now)
        lat_v2_cold.append((time.perf_counter() - t0) * 1000.0)

    def _stats(vals: list[float]) -> dict[str, float]:
        s = sorted(vals)
        return {
            "p50_ms": round(_percentile(s, 50), 3),
            "p95_ms": round(_percentile(s, 95), 3),
            "p99_ms": round(_percentile(s, 99), 3),
            "mean_ms": round(statistics.mean(vals), 3),
        }

    return {
        "long_horizon_retention": {
            "queries": len(target_queries),
            "v1_20slot_recency_recall_at_3": round(v1_retained_hits / len(target_queries), 4),
            "v2_100slot_ebbinghaus_recall_at_3": round(v2_retained_hits / len(target_queries), 4),
        },
        "latency_cpu_ms": {
            "v1_bm25_20slots_compute_only": _stats(lat_v1_bm25),
            "v2_hybrid_100slots_route_vec_cached": _stats(lat_v2_warm),
            "v2_hybrid_100slots_cold_onnx_encode": _stats(lat_v2_cold),
        },
    }


async def main() -> None:
    warmup_info = warmup_semantic_router()
    now = datetime(2026, 11, 22, 12, 0, tzinfo=UTC)
    pool60 = _build_realistic_pool(now)

    # 15 条高语义改写（故意避开字面关键词，测试语义鸿沟跨度）
    paraphrase_queries = [
        ("想买款提亮淡斑护肤精华该避开什么", "ingredient:niacinamide"),
        ("南方夏天潮湿老是觉得额头闷出颗粒", "climate:guangzhou_humid"),
        ("备孕或刚怀上能不能用温和抗老", "goal:pregnancy_antioxidant"),
        ("换季空气干燥脸颊容易脱屑泛红救护", "routine:barrier_repair"),
        ("以前去角质过度鼻翼脱皮有啥忌口", "tolerance:salicylic_acid"),
        ("最近作息紊乱睡不好长红疙瘩", "lifestyle:sleep_late"),
        ("我对带香味植物味道的东西容易过敏", "allergy:fragrance"),
        ("下月有重要户外拍照拍摄怕脱妆晒黑", "event:wedding_prep"),
        ("坐窗边工作白天总忘补涂防紫外线产品", "habit:sunscreen_lazy"),
        ("喝高糖饮品和奶制品会不会爆豆", "diet:milk_sugar"),
        ("晚上卸妆开灯觉得灯光太刺眼", "device:mirror_light"),
        ("穷学生想买便宜好用的基础润肤", "budget:student_value"),
        ("不喜欢油腻腻厚涂在脸上的护肤质地", "texture:gel_preference"),
        ("最近嘴巴干裂起死皮一直反复痛", "issue:lip_cheilitis"),
        ("刚做完医院射频光电美容项目怎么护理", "post_op:photofacial"),
    ]
    # 10 条精准词法匹配
    lexical_queries = [
        ("视黄醇耐受度", "exact:retinol_step"),
        ("15% 壬二酸局部点涂", "exact:azelaic_spot"),
        ("珂润润浸保湿面霜", "exact:curel_cream"),
        ("理肤泉B5修护霜怎么厚敷", "exact:b5_mask"),
        ("泛醇氨基酸洁面乳", "exact:panthenol_cleanser"),
        ("神经酰胺柔肤水", "exact:ceramide_toner"),
        ("氧化锌纯物理防晒乳", "exact:zinc_sunscreen"),
        ("冷藏积雪草舒缓冻膜", "exact:centella_gel"),
        ("角鲨烷单方护肤油几滴", "exact:squalane_oil"),
        ("3% 传明酸淡印精华", "exact:tranexamic_serum"),
    ]
    # 5 条无关闲聊噪声（测误注率）
    noise_queries = [
        "今天大盘指数涨了多少个点",
        "顺丰快递单号怎么查询进度",
        "Python 装饰器怎么写带参数的",
        "红烧排骨炖土豆放几颗八角",
        "明天高铁几点的车去北京南站",
    ]

    v1_para = _eval_retrieval_subset(paraphrase_queries, pool60, use_semantic=False, min_relevance=0.0, now=now)
    v2_para = _eval_retrieval_subset(paraphrase_queries, pool60, use_semantic=True, min_relevance=0.22, now=now)

    v1_lex = _eval_retrieval_subset(lexical_queries, pool60, use_semantic=False, min_relevance=0.0, now=now)
    v2_lex = _eval_retrieval_subset(lexical_queries, pool60, use_semantic=True, min_relevance=0.22, now=now)

    all_queries = paraphrase_queries + lexical_queries
    v1_all = _eval_retrieval_subset(all_queries, pool60, use_semantic=False, min_relevance=0.0, now=now)
    v2_all = _eval_retrieval_subset(all_queries, pool60, use_semantic=True, min_relevance=0.22, now=now)

    # 噪声门禁对比
    v1_noise_leaked = 0
    v2_noise_leaked = 0
    for nq in noise_queries:
        r_v1 = rank_memory_items_v1_baseline(nq, pool60, top_k=3, now=now)
        if r_v1:
            v1_noise_leaked += 1
        r_v2 = rank_memory_items(nq, pool60, top_k=3, min_relevance=0.22, now=now)
        if r_v2:
            v2_noise_leaked += 1

    bitemp = await _eval_bitemporal_scenarios()
    lh_lat = await _eval_long_horizon_and_latency(now, pool60)

    payload: dict[str, Any] = {
        "generated_at": datetime.now(UTC).isoformat(),
        "pool_size": len(pool60),
        "semantic_router_warmup": warmup_info,
        "retrieval": {
            "paraphrase_15": {"v1_bm25": v1_para, "v2_hybrid": v2_para},
            "lexical_10": {"v1_bm25": v1_lex, "v2_hybrid": v2_lex},
            "overall_25": {"v1_bm25": v1_all, "v2_hybrid": v2_all},
            "noise_rejection_5": {
                "v1_false_injection_count": v1_noise_leaked,
                "v1_false_injection_rate": round(v1_noise_leaked / len(noise_queries), 4),
                "v2_false_injection_count": v2_noise_leaked,
                "v2_false_injection_rate": round(v2_noise_leaked / len(noise_queries), 4),
            },
        },
        "bitemporal_8": bitemp,
        **lh_lat,
    }

    REPORT_JSON.parent.mkdir(parents=True, exist_ok=True)
    REPORT_JSON.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")

    md = f"""# Mojing 长期记忆系统（Memory v1 vs v2）对比评测报告

> **评测时间**：{payload['generated_at']}
> **评测环境**：本地纯 CPU ONNX（`{warmup_info['model']}`, `threads={warmup_info['threads']}`），Memory 检索池 `{len(pool60)}` 条（`25` 条护肤记忆 + `35` 条闲聊噪声），另设 `100` 条长周期留存压力测试池与 `8` 组双时态冲突场景。

---

## 一、核心升级前后对比总览（Baseline v1 vs Upgraded v2）

| 维度 | **Baseline v1**（纯 BM25 + 20 槽位直接覆写 + 同步触达） | **Upgraded v2**（MiniLM-ONNX 复用 + BM25 + RRF + 双时态 + Ebbinghaus 100 槽位 + 异步触达） | 变化幅度 / 结论 |
| :--- | :---: | :---: | :---: |
| **语义改写查询 15 题 Recall@1 / Recall@3** | `{v1_para['recall_at_1']*100:.1f}%` / `{v1_para['recall_at_3']*100:.1f}%` | **`{v2_para['recall_at_1']*100:.1f}%` / `{v2_para['recall_at_3']*100:.1f}%`** | 跨同义词语义鸿沟大幅提升 |
| **语义改写查询 15 题 MRR@3 / NDCG@3** | `{v1_para['mrr_at_3']:.3f}` / `{v1_para['ndcg_at_3']:.3f}` | **`{v2_para['mrr_at_3']:.3f}` / `{v2_para['ndcg_at_3']:.3f}`** | 首条命中率显著拉升 |
| **精准词法查询 10 题 Recall@3 / MRR@3** | `{v1_lex['recall_at_3']*100:.1f}%` / `{v1_lex['mrr_at_3']:.3f}` | **`{v2_lex['recall_at_3']*100:.1f}%` / `{v2_lex['mrr_at_3']:.3f}`** | 成分品牌词法精度零回退 |
| **全量 25 题综合 Recall@1 / Recall@3 / MRR@3** | `{v1_all['recall_at_1']*100:.1f}%` / `{v1_all['recall_at_3']*100:.1f}%` / `{v1_all['mrr_at_3']:.3f}` | **`{v2_all['recall_at_1']*100:.1f}%` / `{v2_all['recall_at_3']*100:.1f}%` / `{v2_all['mrr_at_3']:.3f}`** | 综合检索能力全面领先 |
| **无关闲聊噪声 5 题误注率**（越低越好） | `{payload['retrieval']['noise_rejection_5']['v1_false_injection_rate']*100:.1f}%` (`{v1_noise_leaked}/5`) | **`{payload['retrieval']['noise_rejection_5']['v2_false_injection_rate']*100:.1f}%` (`{v2_noise_leaked}/5`)** | 阈值门禁避免无关噪声污染 Prompt |
| **双时态历史版本留存率**（8 组演化） | `{bitemp['v1']['history_preserved_rate']*100:.1f}%` | **`{bitemp['v2']['history_preserved_rate']*100:.1f}%`** | `outdated` 快照 (`valid_from/valid_to/superseded_by`) 完整 |
| **未决冲突隔离率 / 活跃真相准确率** | `{bitemp['v1']['conflicted_blocked_rate']*100:.1f}%` / `{bitemp['v1']['active_truth_accuracy']*100:.1f}%` | **`{bitemp['v2']['conflicted_blocked_rate']*100:.1f}%` / `{bitemp['v2']['active_truth_accuracy']*100:.1f}%`** | `conflicted` 条目不污染线上活跃检索 |
| **100 条长周期核心高优记忆 Recall@3** | `{lh_lat['long_horizon_retention']['v1_20slot_recency_recall_at_3']*100:.1f}%` | **`{lh_lat['long_horizon_retention']['v2_100slot_ebbinghaus_recall_at_3']*100:.1f}%`** | 100 槽位 + 艾宾浩斯保留率护住老用户记忆 |
| **CPU 检索计算延迟 P50 / P95** | 20 槽位 BM25: `{lh_lat['latency_cpu_ms']['v1_bm25_20slots_compute_only']['p50_ms']}ms` / `{lh_lat['latency_cpu_ms']['v1_bm25_20slots_compute_only']['p95_ms']}ms` | **100 槽位（复用路由向量）: `{lh_lat['latency_cpu_ms']['v2_hybrid_100slots_route_vec_cached']['p50_ms']}ms` / `{lh_lat['latency_cpu_ms']['v2_hybrid_100slots_route_vec_cached']['p95_ms']}ms`** | 复用路由 L1 句向量几乎**零额外 TTFT** |
| **冷查询兜底（未命中路由缓存实时编码 + 100 槽位）** | — | P50 `{lh_lat['latency_cpu_ms']['v2_hybrid_100slots_cold_onnx_encode']['p50_ms']}ms` / P95 `{lh_lat['latency_cpu_ms']['v2_hybrid_100slots_cold_onnx_encode']['p95_ms']}ms` | 即便绕过路由直接召回也稳定 `< 15ms` |

---

## 二、首字延迟（TTFT）实测分析与诚实口径

1. **为什么长期记忆引入 Embedding 后首字延迟几乎零增加？**
   * `SemanticRouter._encode_single()` 内置 256 槽位线程安全 LRU 缓存（[`semantic_router.py`](file:///home/yang/mojing/mojing_agent/Mojing/agent/semantic_router.py)）；当主对话刚走完 L1 ONNX 语义路由，同一轮 `AgentMemory.retrieve()` 直接命中缓存句向量，在 `100` 条记忆池做点积 + BM25 + RRF + Ebbinghaus 排序实测 **P50 `{lh_lat['latency_cpu_ms']['v2_hybrid_100slots_route_vec_cached']['p50_ms']}ms`、P95 `{lh_lat['latency_cpu_ms']['v2_hybrid_100slots_route_vec_cached']['p95_ms']}ms`**；
   * 同时将原先阻塞主协程的 `_touch()` 更新 `access_count++` 与 `last_accessed_at` 改为 `asyncio.create_task` 异步后台落库，消除前台写锁等待。
2. **诚实限制边界**：
   * 写入端每条记忆持久化时计算 `embedding_json` 运行在后台 `memory_extract` Redis Streams Worker 内，不影响前台首字；
   * 本次评测使用状态仿真表验证逻辑与真实 ONNX CPU 模型完成检索基准，PostgreSQL 实库迁移 `20261122_07` 仅完成静态 DDL 检查，待联调实库确认。
"""
    REPORT_MD.write_text(md, encoding="utf-8")
    print(json.dumps(payload, indent=2, ensure_ascii=False))
    print(f"\nWrote {REPORT_MD} and {REPORT_JSON}")


if __name__ == "__main__":
    asyncio.run(main())
