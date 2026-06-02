"""Tests for App/Device prompt surface separation."""

from __future__ import annotations

from pathlib import Path

from admin.prompt_files import make_prompt_file_map
from Mojing.config import load_stable_sections


def _prompt(stage: str, surface: str) -> str:
    return "\n\n---\n\n".join(load_stable_sections(stage=stage, prompt_surface=surface))


def test_device_surface_uses_independent_prompt_bundle() -> None:
    app_prompt = _prompt("novice", "app")
    device_prompt = _prompt("novice", "device")

    assert "硬件魔镜主 Agent" not in app_prompt
    assert "硬件魔镜主 Agent" in device_prompt
    assert "硬件魔镜语感" in device_prompt
    assert "硬件新手期：首次见面体验" in device_prompt
    assert "Soul · 闺蜜的灵魂" not in device_prompt
    assert "时期定位：新手期（初识期）" not in device_prompt


def test_device_journey_falls_back_only_inside_device_bundle() -> None:
    device_prompt = _prompt("explore", "device")

    assert "硬件新手期：首次见面体验" in device_prompt
    assert "时期定位：探索期" not in device_prompt
    assert "时期定位：新手期（初识期）" not in device_prompt


def test_admin_prompt_map_exposes_device_bundle_separately() -> None:
    workspace = Path("/tmp/workspace")
    entries = make_prompt_file_map(workspace, Path("/tmp/subagent"))

    assert entries["device_agent"].path == workspace / "device" / "Agent.md"
    assert entries["device_soul"].path == workspace / "device" / "SOUL.md"
    assert entries["device_tool"].path == workspace / "device" / "TOOL.md"
    assert entries["device_novice"].path == workspace / "device" / "journey" / "novice.md"
    assert entries["agent"].group == "App 主 Agent"
    assert entries["device_agent"].group == "硬件魔镜 Device"
