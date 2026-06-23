from __future__ import annotations

import yaml


DEVICE_ONBOARDING_SCENARIO = "script/scenarios/device/D01_v1_onboarding_smooth.yaml"


def test_device_onboarding_photo_consent_turn_only_dispatches_capture() -> None:
    scenario = yaml.safe_load(open(DEVICE_ONBOARDING_SCENARIO, encoding="utf-8")) or {}
    turns = {turn["id"]: turn for turn in scenario["turns"]}
    consent_turn = turns["T02_agree_photo"]
    assertions = consent_turn["hard_assertions"]
    observe_text = "\n".join(consent_turn["observe"])

    assert scenario["protocol"] == "v1_chat_completions"
    assert scenario["endpoint"] == "/v1/chat/completions"
    assert {"reply_non_empty": True} in assertions
    assert {"first_token_non_empty": True} in assertions
    assert {"main_reply_non_empty": True} in assertions
    assert {"tool_called": "device_command"} in assertions
    assert {"tool_called_count": "device_command:1"} in assertions
    assert {"tool_result_action": "device_command:photo_ready"} in assertions
    assert {"not_tool_called": "analyze_image"} in assertions
    assert "first token 只做短弱接话" in observe_text
    assert "固定拍照仪式" in observe_text
    assert "只下发一次 capture_photo 指令" in observe_text
    assert "拍照口播由后端负责" not in observe_text
    assert "硬件拍照引导" not in observe_text
