import unittest
from datetime import datetime, date

from Mojing.agent.skin_trend import (
    severity_to_level,
    compute_trends,
    render_trend_facts,
    render_timeline,
    _classify_direction,
)


def _profile(created_at, signals):
    return {
        "profile_id": 1,
        "created_at": created_at,
        "signals_json": signals,
    }


class TestSeverityToLevel(unittest.TestCase):
    def test_three_tiers_not_folded(self) -> None:
        self.assertEqual(severity_to_level({"severity": "轻度"}), 1)
        self.assertEqual(severity_to_level({"severity": "中度"}), 2)  # 不折叠成 3
        self.assertEqual(severity_to_level({"severity": "重度"}), 3)

    def test_fallback_to_severity_level(self) -> None:
        self.assertEqual(severity_to_level({"severityLevel": 0}), 0)
        self.assertEqual(severity_to_level({"severityLevel": 1}), 1)
        self.assertEqual(severity_to_level({"severityLevel": 2}), 3)

    def test_severity_level_3_maps_to_3(self) -> None:
        self.assertEqual(severity_to_level({"severityLevel": 3}), 3)


class TestComputeTrends(unittest.TestCase):
    def _worsen_then_improve(self):
        # 鼻翼黑头：轻 → 重 → 轻（先加重后改善）
        return [
            _profile(datetime(2026, 5, 20, 9), [
                {"signalCode": "黑头", "severity": "轻度", "locationText": "鼻翼"}]),
            _profile(datetime(2026, 5, 26, 9), [
                {"signalCode": "黑头", "severity": "重度", "locationText": "鼻翼"}]),
            _profile(datetime(2026, 6, 2, 9), [
                {"signalCode": "黑头", "severity": "轻度", "locationText": "鼻翼"}]),
        ]

    def test_direction_worsen_then_improve(self) -> None:
        trends = compute_trends(self._worsen_then_improve())
        t = next(t for t in trends if t.concern == "黑头" and t.region == "鼻翼")
        self.assertEqual(t.direction, "先加重后改善")
        self.assertEqual(t.window_start, datetime(2026, 5, 20).date())
        self.assertEqual(t.window_end, datetime(2026, 6, 2).date())
        self.assertEqual([p.level for p in t.points], [1, 3, 1])

    def test_direction_flat(self) -> None:
        rows = [
            _profile(datetime(2026, 5, 20, 9), [
                {"signalCode": "毛孔", "severity": "重度", "locationText": "T区"}]),
            _profile(datetime(2026, 6, 2, 9), [
                {"signalCode": "毛孔", "severity": "重度", "locationText": "T区"}]),
        ]
        trends = compute_trends(rows)
        t = next(t for t in trends if t.concern == "毛孔")
        self.assertEqual(t.direction, "持续无变化")

    def test_coverage_counts_distinct_days_over_window(self) -> None:
        trends = compute_trends(self._worsen_then_improve())
        t = next(t for t in trends if t.concern == "黑头")
        # 窗口 5.20–6.2 共 14 天，3 个有效天 → coverage = 3/14
        self.assertAlmostEqual(t.coverage, 3 / 14, places=4)

    def test_level0_signal_skipped(self) -> None:
        # severityLevel:0 的信号不应产生趋势点；只有 6.2 的重度才有效
        rows = [
            _profile(datetime(2026, 5, 20, 9), [
                {"signalCode": "黑头", "severityLevel": 0, "locationText": "鼻翼"}]),
            _profile(datetime(2026, 6, 2, 9), [
                {"signalCode": "黑头", "severity": "重度", "locationText": "鼻翼"}]),
        ]
        trends = compute_trends(rows)
        t = next((t for t in trends if t.concern == "黑头" and t.region == "鼻翼"), None)
        self.assertIsNotNone(t)
        # 只有 6.2 一个点
        self.assertEqual(len(t.points), 1)
        self.assertEqual(t.points[0].business_date, datetime(2026, 6, 2).date())
        self.assertEqual(t.direction, "仅一次记录")

    def test_single_point_direction(self) -> None:
        rows = [
            _profile(datetime(2026, 6, 1, 9), [
                {"signalCode": "粉刺", "severity": "中度", "locationText": "额头"}]),
        ]
        trends = compute_trends(rows)
        t = next(t for t in trends if t.concern == "粉刺" and t.region == "额头")
        self.assertEqual(t.direction, "仅一次记录")

    def test_multi_region_split(self) -> None:
        rows = [
            _profile(datetime(2026, 6, 1, 9), [
                {"signalCode": "黑头", "severity": "轻度", "locationText": "鼻翼·额头"}]),
        ]
        trends = compute_trends(rows)
        concerns = {t.region for t in trends if t.concern == "黑头"}
        self.assertIn("鼻翼", concerns)
        self.assertIn("额头", concerns)

    def test_direction_gradual_improvement(self) -> None:
        # 重度 → 轻度
        rows = [
            _profile(datetime(2026, 5, 1, 9), [
                {"signalCode": "丘疹", "severity": "重度", "locationText": "脸颊"}]),
            _profile(datetime(2026, 5, 10, 9), [
                {"signalCode": "丘疹", "severity": "轻度", "locationText": "脸颊"}]),
        ]
        trends = compute_trends(rows)
        t = next(t for t in trends if t.concern == "丘疹" and t.region == "脸颊")
        self.assertEqual(t.direction, "缓降改善")

    def test_direction_fluctuation(self) -> None:
        # levels [1, 3, 2]（轻→重→中，末>首）→ 波动
        rows = [
            _profile(datetime(2026, 5, 1, 9), [
                {"signalCode": "泛红", "severity": "轻度", "locationText": "脸颊"}]),
            _profile(datetime(2026, 5, 10, 9), [
                {"signalCode": "泛红", "severity": "重度", "locationText": "脸颊"}]),
            _profile(datetime(2026, 5, 20, 9), [
                {"signalCode": "泛红", "severity": "中度", "locationText": "脸颊"}]),
        ]
        trends = compute_trends(rows)
        t = next(t for t in trends if t.concern == "泛红" and t.region == "脸颊")
        self.assertEqual([p.level for p in t.points], [1, 3, 2])
        self.assertEqual(t.direction, "波动")

    def test_direction_improve_then_relapse(self) -> None:
        # levels [3, 1, 3]（重→轻→重）→ 先改善后反复
        rows = [
            _profile(datetime(2026, 5, 1, 9), [
                {"signalCode": "脓疱", "severity": "重度", "locationText": "下巴"}]),
            _profile(datetime(2026, 5, 10, 9), [
                {"signalCode": "脓疱", "severity": "轻度", "locationText": "下巴"}]),
            _profile(datetime(2026, 5, 20, 9), [
                {"signalCode": "脓疱", "severity": "重度", "locationText": "下巴"}]),
        ]
        trends = compute_trends(rows)
        t = next(t for t in trends if t.concern == "脓疱" and t.region == "下巴")
        self.assertEqual([p.level for p in t.points], [3, 1, 3])
        self.assertEqual(t.direction, "先改善后反复")

    def test_per_concern_coverage(self) -> None:
        # concern A（黑头/鼻翼）：5.1, 5.2, 5.3 共 3 天窗口，2 次观测 → coverage 2/3
        # concern B（色斑/脸颊）：5.1, 5.10 共 10 天窗口，2 次观测 → coverage 2/10
        # 两者窗口不同，各自独立计算
        rows = [
            _profile(datetime(2026, 5, 1, 9), [
                {"signalCode": "黑头", "severity": "轻度", "locationText": "鼻翼"},
                {"signalCode": "色斑", "severity": "轻度", "locationText": "脸颊"},
            ]),
            _profile(datetime(2026, 5, 3, 9), [
                {"signalCode": "黑头", "severity": "中度", "locationText": "鼻翼"},
            ]),
            _profile(datetime(2026, 5, 10, 9), [
                {"signalCode": "色斑", "severity": "中度", "locationText": "脸颊"},
            ]),
        ]
        trends = compute_trends(rows)
        t_a = next(t for t in trends if t.concern == "黑头" and t.region == "鼻翼")
        t_b = next(t for t in trends if t.concern == "色斑" and t.region == "脸颊")
        # A: 2 观测 / (5.3 - 5.1 + 1 = 3天) = 2/3
        self.assertAlmostEqual(t_a.coverage, 2 / 3, places=4)
        # B: 2 观测 / (5.10 - 5.1 + 1 = 10天) = 2/10
        self.assertAlmostEqual(t_b.coverage, 2 / 10, places=4)


class TestClassifyDirection(unittest.TestCase):
    def test_single_level_is_one_record(self) -> None:
        self.assertEqual(_classify_direction([2]), "仅一次记录")

    def test_all_same_multiple_points(self) -> None:
        self.assertEqual(_classify_direction([2, 2, 2]), "持续无变化")

    def test_no_nonzero(self) -> None:
        self.assertEqual(_classify_direction([0, 0]), "无有效记录")


class TestRender(unittest.TestCase):
    def test_trend_facts_block_carries_numbers(self) -> None:
        from tests.test_skin_trend import TestComputeTrends
        rows = TestComputeTrends()._worsen_then_improve()
        block = render_trend_facts(compute_trends(rows))
        self.assertIn("黑头", block)
        self.assertIn("鼻翼", block)
        self.assertIn("先加重后改善", block)
        self.assertIn("5.20", block)

    def test_timeline_lists_each_day(self) -> None:
        from tests.test_skin_trend import TestComputeTrends
        rows = TestComputeTrends()._worsen_then_improve()
        timeline = render_timeline(compute_trends(rows))
        self.assertIn("5.20", timeline)
        self.assertIn("5.26", timeline)
        self.assertIn("6.2", timeline)


if __name__ == "__main__":
    unittest.main()
