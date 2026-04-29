"""Tests for deterministic Skin Diary dispute-state transitions."""

from __future__ import annotations

import sys
import types
import unittest

try:
    import loguru  # noqa: F401
except ModuleNotFoundError:
    sys.modules.setdefault("loguru", types.SimpleNamespace(logger=types.SimpleNamespace(
        info=lambda *_, **__: None,
        debug=lambda *_, **__: None,
        warning=lambda *_, **__: None,
        error=lambda *_, **__: None,
    )))

try:
    import aiomysql  # noqa: F401
except ModuleNotFoundError:
    sys.modules.setdefault(
        "aiomysql",
        types.SimpleNamespace(
            create_pool=None,
            Pool=object,
            pool=types.SimpleNamespace(_PoolConnectionContextManager=object),
        ),
    )

from Mojing.subagent.skin_diary import _derive_dispute_patch, _format_dispute_state


class SkinDiaryDisputeStateTest(unittest.TestCase):
    def test_uploaded_media_after_retake_invitation_moves_to_retake_review(self) -> None:
        patch, close = _derive_dispute_patch(
            {"stage": "retake_invited", "retake_invited": True, "asked_count": 2},
            user_message="我重拍了",
            assistant_reply="收到新照片，我直接复核重点区域和全脸",
            media=["new-image"],
        )

        self.assertFalse(close)
        self.assertTrue(patch["retake_received"])
        self.assertEqual(patch["stage"], "retake_review")

    def test_fallback_confirmation_closes_state(self) -> None:
        patch, close = _derive_dispute_patch(
            {"stage": "concern_confirmation", "asked_count": 2},
            user_message="确认，可以",
            assistant_reply="我按这个当前关注整理护理步骤",
            media=[],
        )

        self.assertTrue(close)
        self.assertTrue(patch["concern_confirmed"])

    def test_confirmation_card_mentioning_steps_does_not_close_without_user_confirmation(self) -> None:
        patch, close = _derive_dispute_patch(
            {"stage": "fallback", "asked_count": 2},
            user_message="还是没检测出来",
            assistant_reply=(
                "我先按你的主诉把它作为用户主诉关注加入当前关注，"
                "它不作为本次图片检测结论。你先确认这版是否准确，"
                "确认后我再按它整理今日护理步骤。"
            ),
            media=[],
        )

        self.assertFalse(close)
        self.assertEqual(patch["stage"], "concern_confirmation")
        self.assertTrue(patch["concern_recorded"])

    def test_can_you_review_original_image_is_not_confirmation(self) -> None:
        patch, close = _derive_dispute_patch(
            {"stage": "concern_confirmation", "asked_count": 2},
            user_message="可以再看一下原图吗",
            assistant_reply="我继续按当前关注帮你复核原图",
            media=[],
        )

        self.assertFalse(close)
        self.assertNotIn("concern_confirmed", patch)

    def test_safe_confirmation_phrases_close_state(self) -> None:
        for message in ("可以了", "这版可以了", "这样可以了"):
            with self.subTest(message=message):
                patch, close = _derive_dispute_patch(
                    {"stage": "concern_confirmation", "asked_count": 2},
                    user_message=message,
                    assistant_reply="我按这个当前关注整理护理步骤",
                    media=[],
                )

                self.assertTrue(close)
                self.assertTrue(patch["concern_confirmed"])

    def test_injected_state_contains_hard_loop_limits(self) -> None:
        block = _format_dispute_state({
            "issue": "下巴闭口",
            "asked_count": 2,
            "retake_invited": True,
            "retake_received": False,
            "stage": "retake_invited",
        })

        self.assertIn("asked=2/3", block)
        self.assertIn("retake_invited=true", block)
        self.assertIn("禁止再次邀请重拍", block)


if __name__ == "__main__":
    unittest.main()
