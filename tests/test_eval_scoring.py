from types import SimpleNamespace

from eval.scoring import judge_tool_turn


def _call(name, arguments):
    return SimpleNamespace(name=name, arguments=arguments)


def test_integer_product_id_must_match_value():
    ok, reason = judge_tool_turn(
        expected_tool="confirm_skincare_cabinet_record",
        tool_calls=[_call("confirm_skincare_cabinet_record", {"product_id": 9999})],
        expected_params={"product_id": 1605},
    )
    assert not ok
    assert "1605" in reason

    ok, _ = judge_tool_turn(
        expected_tool="confirm_skincare_cabinet_record",
        tool_calls=[_call("confirm_skincare_cabinet_record", {"product_id": 1605})],
        expected_params={"product_id": 1605},
    )
    assert ok


def test_dual_tool_turn_requires_every_tool():
    only_weather = [_call("query_weather", {"location": "北京海淀"})]
    ok, reason = judge_tool_turn(
        expected_tool=("query_weather", "list_skincare_cabinet_products"),
        tool_calls=only_weather,
        expected_params={},
        require_all_tools=True,
    )
    assert not ok
    assert "list_skincare_cabinet_products" in reason

    ok, _ = judge_tool_turn(
        expected_tool=("query_weather", "list_skincare_cabinet_products"),
        tool_calls=only_weather + [_call("list_skincare_cabinet_products", {"scope": "in_cabinet"})],
        expected_params={},
        require_all_tools=True,
    )
    assert ok


def test_alternative_tools_still_accept_either_name():
    ok, _ = judge_tool_turn(
        expected_tool=("generate_skin_diary", "notify_skin_diary_chat"),
        tool_calls=[_call("notify_skin_diary_chat", {"intent": "handoff"})],
        expected_params={},
    )
    assert ok


def test_brightness_checks_nested_percentage():
    ok, reason = judge_tool_turn(
        expected_tool="device_command",
        tool_calls=[_call("device_command", {"command": "light_brightness_set", "params": {"percentage": 40}})],
        expected_params={"command": "light_brightness_set", "params": {"percentage": 85}},
    )
    assert not ok
    assert "85" in reason
