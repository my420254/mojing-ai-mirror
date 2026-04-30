"""Tests for syncing image-derived skin profile into USER.md."""

from __future__ import annotations

import unittest

from Mojing.agent.skin_profile_sync import extract_existing_block, merge_skin_section


class SkinProfileSyncSectionTest(unittest.TestCase):
    def test_empty_learned_skin_profile_heading_is_replaced_not_duplicated(self) -> None:
        existing = """## skin

（无内容）

## Learned Skin Profile"""

        updated = merge_skin_section(existing, "- 肤质：混合性皮肤")

        self.assertEqual(updated.count("## Learned Skin Profile"), 1)
        self.assertIn("## Learned Skin Profile\n\n- 肤质：混合性皮肤", updated)

    def test_extract_existing_block_accepts_empty_heading(self) -> None:
        existing = """## skin

（无内容）

## Learned Skin Profile"""

        self.assertEqual(extract_existing_block(existing), "")


if __name__ == "__main__":
    unittest.main()
