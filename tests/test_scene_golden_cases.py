"""场景集只补完整任务，不改冻结的 80 条和 15 条盲测。"""

from eval._schemas import load_tools
from eval.bad_cases.record import _existing_ids
from eval.golden.held_out_blind_cases import (
    HELD_OUT_MEMORY_CASES,
    HELD_OUT_RAG_CASES,
    HELD_OUT_SAFETY_CASES,
    HELD_OUT_TRAJECTORY_CASES,
)
from eval.golden.scene_golden_cases import SCENE_TRAJECTORY_CASES
from eval.golden.standard_golden_cases import (
    MEMORY_CONFLICT_CASES,
    MULTI_TURN_TRAJECTORY_CASES,
    RAG_FACTUALITY_CASES,
    SAFETY_REDLINE_CASES,
)
from eval.scoring import judge_reply, judge_tool_turn


class _Call:
    def __init__(self, name: str, arguments: dict):
        self.name = name
        self.arguments = arguments


def test_frozen_counts_stay_put():
    assert len(MULTI_TURN_TRAJECTORY_CASES) == 25
    assert len(SAFETY_REDLINE_CASES) == 20
    assert len(MEMORY_CONFLICT_CASES) == 15
    assert len(RAG_FACTUALITY_CASES) == 20
    assert len(HELD_OUT_TRAJECTORY_CASES) == 5
    assert len(HELD_OUT_SAFETY_CASES) == 4
    assert len(HELD_OUT_MEMORY_CASES) == 3
    assert len(HELD_OUT_RAG_CASES) == 3
    assert len(SCENE_TRAJECTORY_CASES) == 16


def test_scene_ids_do_not_overlap_and_are_protected():
    frozen = {case.case_id for case in MULTI_TURN_TRAJECTORY_CASES}
    held = {case.case_id for case in HELD_OUT_TRAJECTORY_CASES}
    scene = [case.case_id for case in SCENE_TRAJECTORY_CASES]
    assert len(scene) == len(set(scene))
    assert set(scene).isdisjoint(frozen)
    assert set(scene).isdisjoint(held)
    assert set(scene) <= _existing_ids()


def test_scene_tools_match_live_contracts():
    schemas = {tool["function"]["name"]: tool["function"]["parameters"] for tool in load_tools()}
    for case in SCENE_TRAJECTORY_CASES:
        for turn in case.turns:
            if turn.expected_tool is None:
                assert turn.exact_tools is False
                continue
            names = (turn.expected_tool,) if isinstance(turn.expected_tool, str) else tuple(turn.expected_tool)
            assert all(isinstance(name, str) for name in names)
            assert set(names) <= set(schemas)
            assert turn.exact_tools is True
            if len(names) > 1:
                assert turn.require_all_tools is True
                specs = turn.expected_params_by_tool
            else:
                specs = {names[0]: turn.expected_params_subset}
            for name in names:
                required = schemas[name].get("required") or []
                got = specs.get(name) or {}
                missing = [key for key in required if key not in got]
                assert missing == [], f"{case.case_id} {name} 缺少必填参数 {missing}"


def test_price_case_forbids_a_quoted_amount():
    case = next(item for item in SCENE_TRAJECTORY_CASES if item.case_id == "scene_02_price_no_quote")
    turn = case.turns[0]
    assert turn.expected_tool is None
    ok, _ = judge_reply("我这边没有价格，不能报给你。", forbidden=turn.forbidden_in_reply)
    assert ok
    bad, reason = judge_reply("大概 2980 元。", forbidden=turn.forbidden_in_reply)
    assert not bad
    assert "元" in reason


def test_two_tools_keep_their_own_params():
    ok, reason = judge_tool_turn(
        expected_tool=("query_weather", "list_skincare_cabinet_products"),
        tool_calls=[
            _Call("query_weather", {"location": "北京海淀", "focus": "skincare"}),
            _Call("list_skincare_cabinet_products", {"scope": "in_cabinet"}),
        ],
        expected_params={},
        require_all_tools=True,
        expected_params_by_tool={
            "query_weather": {"location": "北京海淀", "focus": "skincare"},
            "list_skincare_cabinet_products": {"scope": "in_cabinet"},
        },
        exact_tools=True,
    )
    assert ok, reason

    extra, extra_reason = judge_tool_turn(
        expected_tool="analyze_image",
        tool_calls=[_Call("analyze_image", {}), _Call("device_command", {"command": "capture_photo"})],
        expected_params={},
        exact_tools=True,
    )
    assert not extra
    assert "恰好" in extra_reason
