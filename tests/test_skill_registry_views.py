from __future__ import annotations

import unittest

from Mojing.skills import (
    get_deep_report_skill_registry,
    get_main_skill_registry,
    get_skin_diary_skill_registry,
)


class SkillRegistryViewsTest(unittest.TestCase):
    def test_main_registry_hides_skin_diary_objection_skill(self) -> None:
        registry = get_main_skill_registry()

        self.assertIn("skin_diary.first_entry", registry.skill_names)
        self.assertIn("skin_diary.offer_refresh", registry.skill_names)
        self.assertNotIn("skin_diary_objection_recheck", registry.skill_names)
        self.assertNotIn("skin_diary_objection_recheck", registry.render_index())
        with self.assertRaises(KeyError):
            registry.require("skin_diary_objection_recheck")

    def test_skin_diary_registry_only_exposes_objection_skill(self) -> None:
        registry = get_skin_diary_skill_registry()

        self.assertEqual(registry.skill_names, ["skin_diary_objection_recheck"])
        self.assertIn("skin_diary_objection_recheck", registry.render_index())
        self.assertIsNotNone(registry.require("skin_diary_objection_recheck"))
        with self.assertRaises(KeyError):
            registry.require("skin_diary.first_entry")

    def test_deep_report_registry_is_empty(self) -> None:
        registry = get_deep_report_skill_registry()

        self.assertEqual(registry.skill_names, [])
        self.assertEqual(registry.render_index(), "")

