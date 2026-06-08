import unittest
from datetime import datetime

from Mojing.agent.skin_trend import (
    severity_to_level,
    compute_trends,
    render_trend_facts,
    render_timeline,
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
