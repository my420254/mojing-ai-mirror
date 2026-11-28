from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from Mojing.skills import (
    get_deep_report_skill_registry,
    get_main_skill_registry,
    get_skin_diary_skill_registry,
)


class SkillRegistryViewsTest(unittest.TestCase):

    def test_parse_standard_metadata_scene_materialization(self) -> None:
        from Mojing.skills.base import parse_skill_markdown

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sample" / "SKILL.md"
            path.parent.mkdir(parents=True)
            path.write_text(
                "---\nname: sample\ndescription: sample scene\n"
                "metadata:\n  simpleclaw_materialization: scene\n---\nbody\n",
                encoding="utf-8",
            )
            document = parse_skill_markdown(path)
            self.assertEqual(document.descriptor.materialization, "scene")

    def test_main_registry_hides_skin_diary_objection_skill(self) -> None:
        registry = get_main_skill_registry()

        self.assertIn("deep_report.offer", registry.skill_names)
        self.assertIn("skin_diary.offer_refresh", registry.skill_names)
        self.assertNotIn("skin_diary.first_entry", registry.skill_names)
        self.assertNotIn("skin_diary_objection_recheck", registry.skill_names)
        self.assertNotIn("skin_diary_objection_recheck", registry.render_index())
        with self.assertRaises(KeyError):
            registry.require("skin_diary_objection_recheck")
        with self.assertRaises(KeyError):
            registry.require("skin_diary.first_entry")

    def test_main_registry_renders_skincare_cabinet_metadata(self) -> None:
        registry = get_main_skill_registry()
        index = registry.render_index()

        self.assertIn("name: skincare_cabinet", index)
        self.assertIn("description: 处理护肤品识别、护肤柜查询和录入相关场景。", index)
        self.assertIn(
            "when_to_use: 仅当用户上传了护肤品或化妆品图片，或明确要求将某产品录入护肤柜、发起产品资料调研时使用；日常闲聊提及或评价外部产品时不使用。",
            index,
        )
        self.assertIn("materialization: scene", index)

    def test_main_registry_renders_deep_report_offer_metadata(self) -> None:
        registry = get_main_skill_registry()
        index = registry.render_index()

        self.assertIn("name: deep_report.offer", index)
        self.assertIn("description: 主 Agent 在探索期对是否进入深度分析报告场景的邀请、确认与触发协议。", index)
        self.assertIn("materialization: scene", index)

    def test_skin_diary_registry_only_exposes_objection_skill(self) -> None:
        registry = get_skin_diary_skill_registry()

        self.assertEqual(registry.skill_names, ["skin_diary.current_concern_review"])
        self.assertIn("skin_diary.current_concern_review", registry.render_index())
        self.assertIsNotNone(registry.require("skin_diary.current_concern_review"))
        with self.assertRaises(KeyError):
            registry.require("skin_diary.offer_refresh")

    def test_deep_report_registry_is_empty(self) -> None:
        registry = get_deep_report_skill_registry()

        self.assertEqual(registry.skill_names, [])
        self.assertEqual(registry.render_index(), "")

    def test_main_registry_only_exposes_four_multi_turn_scene_skills(self) -> None:
        from Mojing.config import load_compliance

        registry = get_main_skill_registry()
        index = registry.render_index()

        self.assertEqual(
            set(registry.skill_names),
            {
                "deep_report.offer",
                "device_connection_help",
                "skin_diary.offer_refresh",
                "skincare_cabinet",
            },
        )
        self.assertNotIn("acute_allergic_reaction_triage", registry.skill_names)
        self.assertNotIn("ingredient_conflict_warning", registry.skill_names)
        self.assertNotIn("acute_allergic_reaction_triage", index)
        self.assertNotIn("ingredient_conflict_warning", index)
        self.assertNotIn("skin_diary.current_concern_review", registry.skill_names)

        compliance_text = load_compliance()
        self.assertIn("果酸", compliance_text)
        self.assertIn("维A醇", compliance_text)
        self.assertIn("皮肤科", compliance_text)
