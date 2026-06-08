import unittest
from datetime import datetime

from Mojing.agent.skin_trend import compute_trends
from Mojing.agent.skin_guardrail import verify_skin_memory


def _trends():
    rows = [
        {"created_at": datetime(2026, 5, 20, 9), "signals_json": [
            {"signalCode": "黑头", "severity": "轻度", "locationText": "鼻翼"}]},
        {"created_at": datetime(2026, 5, 26, 9), "signals_json": [
            {"signalCode": "黑头", "severity": "重度", "locationText": "鼻翼"}]},
        {"created_at": datetime(2026, 6, 2, 9), "signals_json": [
            {"signalCode": "黑头", "severity": "轻度", "locationText": "鼻翼"}]},
    ]
    return compute_trends(rows)


class TestVerifySkinMemory(unittest.TestCase):
    def test_matching_direction_passes(self) -> None:
        result = verify_skin_memory(
            description="鼻翼黑头先加重后改善，与水杨酸洁面有关。",
            content="黑头（鼻翼）：\n  5.20 轻度\n  5.26 重度\n  6.2 轻度",
            trends=_trends(),
        )
        self.assertTrue(result.ok)
        self.assertEqual(result.violations, [])

    def test_contradicting_direction_rejected(self) -> None:
        result = verify_skin_memory(
            description="鼻翼黑头持续加重，越来越严重。",  # 与"先加重后改善"矛盾
            content="...",
            trends=_trends(),
        )
        self.assertFalse(result.ok)
        self.assertTrue(any("方向" in v for v in result.violations))
        # 子串/同义 token（持续加重 / 越来越严重）只记一次
        self.assertEqual(len(result.violations), 1)
        # 回退骨架可用
        self.assertIn("先加重后改善", result.skeleton_description)
        self.assertTrue(result.skeleton_timeline)

    def test_no_trends_passes_noop(self) -> None:
        result = verify_skin_memory(description="任意", content="任意", trends=[])
        self.assertTrue(result.ok)


if __name__ == "__main__":
    unittest.main()
