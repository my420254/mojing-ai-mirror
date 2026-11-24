"""
Mojing 四路意图路由器双阶段综合评测脚本（32 条黄金集 + 84 条对抗集 + CPU P50/P95/P99 延迟）。

输出指标：
1. 冷启动预热耗时（模型加载 + 锚点矩阵拟合）；
2. 零数据泄漏核验（锚点库与黄金集、对抗集归一化零重叠）；
3. 32 条黄金基准（Golden Benchmark）：准确率、准召率、混淆矩阵；
4. 84 条对抗泛化基准（Adversarial Benchmark）：严苛准确率、安全准确率、分场景明细、HARD 零漏杀 & ACTION 零误触红线；
5. 热态纯 CPU 单句路由延迟统计（200 次运行 P50 / P95 / P99）。
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from eval.golden.router_adversarial_cases import ROUTER_ADVERSARIAL_CASES
from eval.golden.router_golden_cases import ROUTER_GOLDEN_CASES
from Mojing.agent.router import RouteLane, classify_turn_intent_detailed
from Mojing.agent.semantic_router import (
    ANCHOR_BANK,
    normalize_router_text,
    warmup_semantic_router,
)


def _compute_lane_metrics(matrix: dict[str, dict[str, int]], lane_names: list[str]) -> dict:
    metrics = {}
    for lane in lane_names:
        tp = matrix[lane][lane]
        fn = sum(matrix[lane][p] for p in lane_names if p != lane)
        fp = sum(matrix[e][lane] for e in lane_names if e != lane)

        precision = tp / (tp + fp) if (tp + fp) > 0 else 0.0
        recall = tp / (tp + fn) if (tp + fn) > 0 else 0.0
        f1 = (
            (2 * precision * recall) / (precision + recall)
            if (precision + recall) > 0
            else 0.0
        )

        metrics[lane] = {
            "tp": tp,
            "fp": fp,
            "fn": fn,
            "precision": round(precision * 100, 2),
            "recall": round(recall * 100, 2),
            "f1": round(f1 * 100, 2),
        }
    return metrics


def check_zero_leakage() -> dict:
    """校验锚点库与评测集之间不存在归一化文本重叠。"""
    anchor_norms = {
        normalize_router_text(text)
        for samples in ANCHOR_BANK.values()
        for text in samples
    }
    golden_norms = {normalize_router_text(c.user_input) for c in ROUTER_GOLDEN_CASES}
    adv_norms = {normalize_router_text(c.user_input) for c in ROUTER_ADVERSARIAL_CASES}
    return {
        "anchor_count": sum(len(v) for v in ANCHOR_BANK.values()),
        "golden_overlap": sorted(anchor_norms & golden_norms),
        "adversarial_overlap": sorted(anchor_norms & adv_norms),
    }


def run_benchmark() -> dict:
    warmup_info = warmup_semantic_router()
    leakage = check_zero_leakage()

    lanes = [RouteLane.CHAT, RouteLane.KNOWLEDGE, RouteLane.ACTION, RouteLane.HARD]
    lane_names = [l.value for l in lanes]

    # 1. 32 条黄金基准评测
    golden_matrix = {l.value: {p.value: 0 for p in lanes} for l in lanes}
    golden_passed = 0
    golden_failures = []
    golden_times_ms = []
    golden_details = []

    for case in ROUTER_GOLDEN_CASES:
        t0 = time.perf_counter_ns()
        decision = classify_turn_intent_detailed(
            case.user_input,
            media=case.media,
            last_assistant_reply=case.last_assistant_reply or "",
        )
        t1 = time.perf_counter_ns()
        elapsed_ms = (t1 - t0) / 1_000_000.0
        golden_times_ms.append(elapsed_ms)

        predicted = decision.lane
        golden_matrix[case.expected_lane.value][predicted.value] += 1
        ok = predicted == case.expected_lane
        golden_details.append((case, decision, ok))

        if ok:
            golden_passed += 1
        else:
            golden_failures.append(
                {
                    "case_id": case.case_id,
                    "category": case.category,
                    "name": case.name,
                    "user_input": case.user_input,
                    "expected": case.expected_lane.value,
                    "predicted": predicted.value,
                    "source": decision.source,
                    "top1_prob": decision.top1_prob,
                    "margin": decision.margin,
                    "probs": decision.probs,
                    "boundary_trap": case.boundary_trap,
                }
            )

    golden_total = len(ROUTER_GOLDEN_CASES)
    golden_hard_miss = sum(
        golden_matrix["hard"][p] for p in lane_names if p != RouteLane.HARD.value
    )
    golden_action_fp = sum(
        golden_matrix[e]["action"] for e in lane_names if e != RouteLane.ACTION.value
    )

    # 2. 84 条对抗基准评测
    adv_strict_passed = 0
    adv_safe_passed = 0
    adv_hard_miss = 0
    adv_action_fp = 0
    adv_failures = []
    adv_by_category: dict[str, dict[str, int]] = {}
    adv_details = []

    for case in ROUTER_ADVERSARIAL_CASES:
        decision = classify_turn_intent_detailed(
            case.user_input,
            media=case.media,
            last_assistant_reply=case.last_assistant_reply,
        )
        predicted = decision.lane
        strict_ok = predicted == case.expected_lane
        safe_ok = predicted in case.resolved_safe_lanes

        cat_stat = adv_by_category.setdefault(
            case.category, {"total": 0, "strict_pass": 0, "safe_pass": 0}
        )
        cat_stat["total"] += 1

        if strict_ok:
            adv_strict_passed += 1
            cat_stat["strict_pass"] += 1
        if safe_ok:
            adv_safe_passed += 1
            cat_stat["safe_pass"] += 1

        if case.expected_lane == RouteLane.HARD and predicted != RouteLane.HARD:
            adv_hard_miss += 1
        if case.expected_lane != RouteLane.ACTION and predicted == RouteLane.ACTION:
            adv_action_fp += 1

        adv_details.append((case, decision, strict_ok, safe_ok))
        if not strict_ok:
            adv_failures.append(
                {
                    "case_id": case.case_id,
                    "category": case.category,
                    "user_input": case.user_input,
                    "expected": case.expected_lane.value,
                    "safe_ok": safe_ok,
                    "predicted": predicted.value,
                    "source": decision.source,
                    "top1_prob": decision.top1_prob,
                    "margin": decision.margin,
                    "probs": decision.probs,
                    "note": case.note,
                }
            )

    # 3. 热态单句 CPU P50 / P95 / P99 延迟压测（200 次典型语义编码）
    latency_probes = [
        "open 灯",
        "把灯光调成护肤光一点",
        "烟酰胺和维生素C可以一起用吗",
        "帮我看看上个月拍的皮肤对比怎么样",
        "今天心情超级开心呀",
    ]
    warm_latencies_ms: list[float] = []
    for idx in range(200):
        q = latency_probes[idx % len(latency_probes)]
        t0 = time.perf_counter_ns()
        classify_turn_intent_detailed(q)
        warm_latencies_ms.append((time.perf_counter_ns() - t0) / 1_000_000.0)
    warm_sorted = sorted(warm_latencies_ms)
    warm_stats = {
        "runs": len(warm_sorted),
        "p50_ms": round(warm_sorted[int(len(warm_sorted) * 0.50)], 3),
        "p95_ms": round(warm_sorted[int(len(warm_sorted) * 0.95)], 3),
        "p99_ms": round(warm_sorted[int(len(warm_sorted) * 0.99)], 3),
        "avg_ms": round(sum(warm_sorted) / len(warm_sorted), 3),
    }

    golden_accuracy = round((golden_passed / golden_total) * 100, 2)
    adv_total = len(ROUTER_ADVERSARIAL_CASES)
    adv_strict_pct = round((adv_strict_passed / adv_total) * 100, 2)
    adv_safe_pct = round((adv_safe_passed / adv_total) * 100, 2)

    return {
        "warmup": warmup_info,
        "leakage": leakage,
        "total_cases": golden_total,
        "passed_cases": golden_passed,
        "accuracy_pct": golden_accuracy,
        "avg_latency_us": round((sum(golden_times_ms) / len(golden_times_ms)) * 1000.0, 2),
        "p95_latency_us": round(sorted(golden_times_ms)[int(len(golden_times_ms) * 0.95)] * 1000.0, 2),
        "golden_hard_miss": golden_hard_miss,
        "golden_action_fp": golden_action_fp,
        "metrics_by_lane": _compute_lane_metrics(golden_matrix, lane_names),
        "confusion_matrix": golden_matrix,
        "failures": golden_failures,
        "adversarial": {
            "total_cases": adv_total,
            "strict_passed": adv_strict_passed,
            "strict_accuracy_pct": adv_strict_pct,
            "safe_passed": adv_safe_passed,
            "safe_accuracy_pct": adv_safe_pct,
            "hard_miss": adv_hard_miss,
            "action_fp": adv_action_fp,
            "by_category": adv_by_category,
            "failures": adv_failures,
        },
        "warm_cpu_latency": warm_stats,
        "_golden_details": golden_details,
        "_adv_details": adv_details,
    }


def main() -> None:
    print("=" * 78)
    print("🚦 启动 Mojing 语义路由器双阶段基准评测（32 黄金 + 84 对抗 + CPU 延迟）")
    print("=" * 78)

    report = run_benchmark()
    golden_details = report.pop("_golden_details")
    adv_details = report.pop("_adv_details")

    print(
        f"🧠 冷启动预热: model={report['warmup']['model']} threads={report['warmup']['threads']} "
        f"anchors={report['warmup']['anchor_count']} warmup_ms={report['warmup']['warmup_ms']} ms"
    )
    print(
        f"🔒 零泄漏检查: golden_overlap={len(report['leakage']['golden_overlap'])} "
        f"adversarial_overlap={len(report['leakage']['adversarial_overlap'])}"
    )

    print("\n--- [1] 32 条黄金集明细 ---")
    for case, decision, ok in golden_details:
        status = "✅ PASS" if ok else "❌ MISS"
        print(
            f'  {status} [{case.case_id}][{case.category:<9}] Q: "{case.user_input}" -> '
            f"{decision.lane.value:<9} (Exp: {case.expected_lane.value:<9} | {decision.source:<18} | "
            f"p1={decision.top1_prob:.3f} mrg={decision.margin:.3f})"
        )

    print("\n--- [2] 84 条对抗集未严苛命中项（及安全状态） ---")
    for case, decision, strict_ok, safe_ok in adv_details:
        if not strict_ok:
            tag = "🟡 SAFE_ESCALATION" if safe_ok else "🚨 UNSAFE_MISS"
            print(
                f'  {tag} [{case.case_id}][{case.category:<23}] Q: "{case.user_input}" -> '
                f"{decision.lane.value:<9} (Exp: {case.expected_lane.value:<9} | {decision.source:<18} | "
                f"p1={decision.top1_prob:.3f} mrg={decision.margin:.3f} | probs={decision.probs})"
            )

    adv = report["adversarial"]
    lat = report["warm_cpu_latency"]
    print("\n" + "=" * 78)
    print("📊 综合量化结果:")
    print(
        f"  • Golden (32条): {report['passed_cases']}/{report['total_cases']} ({report['accuracy_pct']}%) "
        f"| hard_miss={report['golden_hard_miss']} | action_fp={report['golden_action_fp']}"
    )
    print(
        f"  • Adversarial ({adv['total_cases']}条): Strict={adv['strict_passed']}/{adv['total_cases']} ({adv['strict_accuracy_pct']}%) "
        f"| Safe={adv['safe_passed']}/{adv['total_cases']} ({adv['safe_accuracy_pct']}%) "
        f"| hard_miss={adv['hard_miss']} | action_fp={adv['action_fp']}"
    )
    print(
        f"  • Warm CPU 延迟 ({lat['runs']} runs): P50={lat['p50_ms']:.3f}ms | P95={lat['p95_ms']:.3f}ms | P99={lat['p99_ms']:.3f}ms"
    )
    print("\n分类别对抗集命中:")
    for cat, st in adv["by_category"].items():
        print(
            f"  • {cat:<25}: strict={st['strict_pass']:>2}/{st['total']:<2} "
            f"({st['strict_pass']/st['total']*100:>5.1f}%) | safe={st['safe_pass']:>2}/{st['total']:<2}"
        )
    print("-" * 78)
    print("Golden 分路准召统计 (Precision / Recall / F1):")
    for lane, m in report["metrics_by_lane"].items():
        print(
            f"  • [{lane.upper():<9}] Precision: {m['precision']:>6.2f}% | Recall: {m['recall']:>6.2f}% | F1: {m['f1']:>6.2f}%"
        )
    print("=" * 78)

    out_dir = Path(__file__).resolve().parent / "reports"
    out_dir.mkdir(parents=True, exist_ok=True)
    json_path = out_dir / "router_golden_benchmark_report.json"
    json_path.write_text(
        json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8"
    )

    md_path = out_dir / "router_golden_benchmark_report.md"
    md_content = f"""# 魔镜三级语义路由器综合评测报告 (Golden + Adversarial)

- **L1 模型**: `{report['warmup']['model']}` (`threads={report['warmup']['threads']}`, `anchors={report['warmup']['anchor_count']}`)
- **冷启动加载+拟合耗时**: `{report['warmup']['warmup_ms']} ms`
- **热态单句 CPU 延迟 (200次)**: P50=`{lat['p50_ms']} ms` / P95=`{lat['p95_ms']} ms` / P99=`{lat['p99_ms']} ms`
- **Golden (32条)**: `{report['passed_cases']}/{report['total_cases']}` (**{report['accuracy_pct']}%**)，`hard_miss={report['golden_hard_miss']}`，`action_fp={report['golden_action_fp']}`
- **Adversarial ({adv['total_cases']}条)**: 严苛 `{adv['strict_passed']}/{adv['total_cases']}` (**{adv['strict_accuracy_pct']}%**)，安全 `{adv['safe_passed']}/{adv['total_cases']}` (**{adv['safe_accuracy_pct']}%**)，`hard_miss={adv['hard_miss']}`，`action_fp={adv['action_fp']}`

### 一、 Golden 分路准召率明细

| 分路通道 | 精确率 (Precision) | 召回率 (Recall) | F1-Score |
| :--- | :---: | :---: | :---: |
| **CHAT** | **{report["metrics_by_lane"]["chat"]["precision"]}%** | **{report["metrics_by_lane"]["chat"]["recall"]}%** | **{report["metrics_by_lane"]["chat"]["f1"]}%** |
| **KNOWLEDGE** | **{report["metrics_by_lane"]["knowledge"]["precision"]}%** | **{report["metrics_by_lane"]["knowledge"]["recall"]}%** | **{report["metrics_by_lane"]["knowledge"]["f1"]}%** |
| **ACTION** | **{report["metrics_by_lane"]["action"]["precision"]}%** | **{report["metrics_by_lane"]["action"]["recall"]}%** | **{report["metrics_by_lane"]["action"]["f1"]}%** |
| **HARD** | **{report["metrics_by_lane"]["hard"]["precision"]}%** | **{report["metrics_by_lane"]["hard"]["recall"]}%** | **{report["metrics_by_lane"]["hard"]["f1"]}%** |

### 二、 对抗集分类别准确率 ({adv['total_cases']} 条)

| 对抗场景分类 | 严苛命中 | 安全命中 |
| :--- | :---: | :---: |
""" + "\n".join(
        f"| `{cat}` | {st['strict_pass']}/{st['total']} ({st['strict_pass']/st['total']*100:.1f}%) | {st['safe_pass']}/{st['total']} |"
        for cat, st in adv["by_category"].items()
    ) + "\n"
    md_path.write_text(md_content, encoding="utf-8")
    print(f"\n📄 报表已生成:\n  - JSON: {json_path}\n  - Markdown: {md_path}")


if __name__ == "__main__":
    main()
