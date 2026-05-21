"""Real-evaluation harness for GEPA prompt optimization."""

from __future__ import annotations

import asyncio
import itertools
import json
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from script.gepa.bootstrap import ensure_repo_paths
from script.gepa.dataset import BehaviorCheckSpec, CaseSpec, ExampleSpec
from script.gepa.overrides import apply_prompt_overrides

ensure_repo_paths()

import gepa.optimize_anything as oa
from script.runner.runner import run_scenario_dict


@dataclass
class BehaviorCheckResult:
    name: str
    field: str
    passed: bool
    detail: str
    guidance: str
    weight: float


@dataclass
class ScoreBreakdown:
    total_score: float
    hard_score: float
    behavior_score: float
    hard_results: list[dict[str, Any]]
    behavior_results: list[BehaviorCheckResult]


class PromptOptimizationEvaluator:
    """Run real SimpleClaw scenarios and return GEPA-friendly scores."""

    def __init__(self, case: CaseSpec, run_dir: Path, *, enable_oa_logging: bool = True) -> None:
        self.case = case
        self.run_dir = run_dir
        self._eval_counter = itertools.count(1)
        self.enable_oa_logging = enable_oa_logging

    def evaluate(
        self,
        candidate: dict[str, str],
        *,
        example: ExampleSpec,
        opt_state: Any | None = None,
    ) -> tuple[float, dict[str, Any]]:
        eval_index = next(self._eval_counter)
        eval_dir = self.run_dir / "evals" / f"eval_{eval_index:03d}_{example.id}"
        eval_dir.mkdir(parents=True, exist_ok=True)

        scenario = self._build_single_turn_scenario(example)
        with apply_prompt_overrides(self.case, candidate):
            report = asyncio.run(
                run_scenario_dict(
                    scenario,
                    run_dir=eval_dir / "runner",
                    source=f"gepa:{self.case.id}:{example.id}",
                )
            )

        turn = _normalize_turn(dict((report.get("turns") or [{}])[0]))
        breakdown = self._score_turn(example, turn)
        side_info = self._build_side_info(candidate, example, turn, breakdown, opt_state=opt_state)

        if self.enable_oa_logging:
            oa.log(
                f"example={example.id} score={breakdown.total_score:.3f} "
                f"hard={breakdown.hard_score:.3f} behavior={breakdown.behavior_score:.3f}"
            )

        payload = {
            "example": example.id,
            "candidate_keys": sorted(candidate.keys()),
            "score": breakdown.total_score,
            "hard_score": breakdown.hard_score,
            "behavior_score": breakdown.behavior_score,
            "turn": _compact_turn(turn),
            "side_info": side_info,
        }
        (eval_dir / "summary.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return breakdown.total_score, side_info

    def _build_single_turn_scenario(self, example: ExampleSpec) -> dict[str, Any]:
        wait_side_effects_s = (
            example.wait_side_effects_s
            if example.wait_side_effects_s is not None
            else self.case.wait_side_effects_s
        )
        return {
            "id": f"{self.case.id}__{example.id}",
            "name": f"{self.case.name}::{example.id}",
            "agent": self.case.agent,
            "initial_stage": self.case.initial_stage,
            "wait_side_effects_s": wait_side_effects_s,
            "seed": {
                "docs": dict(self.case.seed_docs),
            },
            "turns": [
                {
                    "id": example.id,
                    "user": example.user_query,
                    "media": list(example.media),
                    "phase": "measured",
                    "measure": True,
                    "capture_prompt": True,
                    "capture_prompt_chars": example.prompt_capture_chars,
                    "hard_assertions": list(example.hard_assertions),
                }
            ],
        }

    def _score_turn(self, example: ExampleSpec, turn: dict[str, Any]) -> ScoreBreakdown:
        hard_results = list(turn.get("hard_assertions") or [])
        hard_total = len(hard_results)
        hard_passed = sum(1 for item in hard_results if item.get("passed"))
        hard_score = (hard_passed / hard_total) if hard_total else 1.0

        behavior_results = [self._eval_behavior_check(check, turn) for check in example.behavior_checks]
        behavior_weight = sum(item.weight for item in behavior_results)
        behavior_pass_weight = sum(item.weight for item in behavior_results if item.passed)
        behavior_score = (behavior_pass_weight / behavior_weight) if behavior_weight else 1.0

        total_weight = self.case.score_weights.hard + self.case.score_weights.behavior
        if total_weight <= 0:
            total = hard_score
        else:
            total = (
                self.case.score_weights.hard * hard_score
                + self.case.score_weights.behavior * behavior_score
            ) / total_weight
        return ScoreBreakdown(
            total_score=round(total, 4),
            hard_score=round(hard_score, 4),
            behavior_score=round(behavior_score, 4),
            hard_results=hard_results,
            behavior_results=behavior_results,
        )

    def _eval_behavior_check(self, check: BehaviorCheckSpec, turn: dict[str, Any]) -> BehaviorCheckResult:
        value = _field_text(turn, check.field)
        failures: list[str] = []

        if check.any_of and not any(token in value for token in check.any_of):
            failures.append(f"missing any_of={list(check.any_of)}")
        if check.all_of:
            missing = [token for token in check.all_of if token not in value]
            if missing:
                failures.append(f"missing all_of={missing}")
        if check.none_of:
            present = [token for token in check.none_of if token in value]
            if present:
                failures.append(f"contains forbidden={present}")
        if check.min_len is not None and len(value) < check.min_len:
            failures.append(f"len={len(value)} < min_len={check.min_len}")
        if check.max_len is not None and len(value) > check.max_len:
            failures.append(f"len={len(value)} > max_len={check.max_len}")

        passed = not failures
        detail = "ok" if passed else "; ".join(failures)
        return BehaviorCheckResult(
            name=check.name,
            field=check.field,
            passed=passed,
            detail=detail,
            guidance=check.guidance,
            weight=check.weight,
        )

    def _build_side_info(
        self,
        candidate: dict[str, str],
        example: ExampleSpec,
        turn: dict[str, Any],
        breakdown: ScoreBreakdown,
        *,
        opt_state: Any | None,
    ) -> dict[str, Any]:
        first_token_lane = _collect_first_token_lane(turn, breakdown)
        main_agent_lane = _collect_main_agent_lane(turn, breakdown)
        component_specific = {}
        for spec in self.case.prompt_candidates:
            if example.editable_components and spec.id not in example.editable_components:
                continue
            component_specific[f"{spec.id}_specific_info"] = _build_component_specific_info(
                component_id=spec.id,
                component_role=spec.role,
                example=example,
                first_token_lane=first_token_lane,
                main_agent_lane=main_agent_lane,
            )

        return {
            "Case": self.case.id,
            "Example": example.id,
            "Input": {
                "user_query": example.user_query,
                "media": list(example.media),
                "input_mode": _input_mode(example),
            },
            "Overall Scoring": {
                "total_score": breakdown.total_score,
                "hard_score": breakdown.hard_score,
                "behavior_score": breakdown.behavior_score,
            },
            "Optimization State": {
                "step": getattr(opt_state, "i", None),
                "total_num_evals": getattr(opt_state, "total_num_evals", None),
            },
            **component_specific,
        }


def _field_text(turn: dict[str, Any], field: str) -> str:
    value = turn.get(field)
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False)


def _extract_first_token_prompt(capture: Any) -> str:
    if not isinstance(capture, dict):
        return ""
    messages = ((capture.get("messages") or {}).get("messages") if isinstance(capture.get("messages"), dict) else None)
    if not isinstance(messages, list):
        return ""
    for item in messages:
        if str(item.get("role") or "") == "system":
            return _truncate_text(str(item.get("text_full") or ""), 4000)
    return ""


def _extract_main_system_prompt(captures: list[Any]) -> str:
    for capture in captures:
        if not isinstance(capture, dict):
            continue
        messages = capture.get("messages") or []
        if not isinstance(messages, list):
            continue
        for item in messages:
            if str(item.get("role") or "") == "system":
                stable = str(item.get("stable_prefix_full") or item.get("text_full") or "")
                dynamic = str(item.get("dynamic_tail_full") or "")
                text = stable if not dynamic else f"{stable}\n\n--- dynamic tail ---\n\n{dynamic}"
                return _truncate_text(text, 4000)
    return ""


def _editable_components_by_lane(case: CaseSpec, example: ExampleSpec) -> dict[str, list[str]]:
    first_token: list[str] = []
    main_agent: list[str] = []
    for spec in case.prompt_candidates:
        if example.editable_components and spec.id not in example.editable_components:
            continue
        if spec.id == "first_token_opener":
            first_token.append(spec.id)
        else:
            main_agent.append(spec.id)
    return {
        "first_token": first_token,
        "main_agent": main_agent,
    }


def _build_component_specific_info(
    *,
    component_id: str,
    component_role: str,
    example: ExampleSpec,
    first_token_lane: dict[str, Any],
    main_agent_lane: dict[str, Any],
) -> dict[str, Any]:
    lane = "first_token" if component_id == "first_token_opener" else "main_agent"
    lane_payload = first_token_lane if lane == "first_token" else main_agent_lane
    expected_output = (
        example.expected_first_token_example if lane == "first_token" else example.expected_main_reply_example
    )
    return {
        "Component": {
            "id": component_id,
            "role": component_role,
            "lane": lane,
            "edit_scope": _component_edit_scope(component_id),
        },
        "Task": {
            "user_query": example.user_query,
            "media": list(example.media),
            "input_mode": _input_mode(example),
            "expected_behavior": example.expected_behavior,
            "expected_output_example": expected_output,
            "rubric": _component_rubric(component_id, example),
        },
        "Current Lane Diagnosis": lane_payload,
        "Change Priorities": {
            "focus_this_lane": bool(
                lane_payload.get("failed_hard_assertions") or lane_payload.get("failed_behavior_checks")
            ),
            "do_not_absorb_other_lane_rules": True,
            "other_lane_owned_by": (
                ["first_token_opener"] if lane == "main_agent" else ["main_agent", "novice_journey", "soul_style"]
            ),
        },
    }


def _input_mode(example: ExampleSpec) -> str:
    has_text = bool(example.user_query.strip())
    has_media = bool(example.media)
    if has_text and has_media:
        return "text+media"
    if has_media:
        return "media_only"
    return "text_only"


def _component_edit_scope(component_id: str) -> list[str]:
    if component_id == "first_token_opener":
        return [
            "Only optimize the first-token opener lane.",
            "Do not add main-reply, stage-flow, tool, or orchestration instructions here.",
            "Keep it short and lightweight.",
        ]
    if component_id == "main_agent":
        return [
            "Only optimize the main-reply lane.",
            "This file owns cross-stage, high-level agent boundaries.",
            "Do not add first-token rules here.",
            "Avoid copying novice-stage scene scripts here when they belong in novice_journey.",
        ]
    if component_id == "novice_journey":
        return [
            "Only optimize the main-reply lane.",
            "This file owns novice-stage pacing, first-day hello flow, and early skin-concern progression.",
            "Do not add first-token rules here.",
            "Prefer placing hello/acne stage-specific timing here instead of main_agent.",
        ]
    if component_id == "soul_style":
        return [
            "Only optimize the main-reply lane.",
            "This file owns tone, intimacy, and companion-style wording.",
            "Do not add first-token rules, tool policies, or stage-flow ownership here.",
        ]
    return [
        "Only optimize the assigned component scope.",
        "Do not absorb rules that belong to other prompt components.",
    ]


def _component_rubric(component_id: str, example: ExampleSpec) -> list[str]:
    rubric = list(example.rubric)
    if component_id == "first_token_opener":
        return [item for item in rubric if "first token" in item.lower() or "first token" in item]
    return [item for item in rubric if "first token" not in item.lower()]


def _collect_first_token_lane(turn: dict[str, Any], breakdown: ScoreBreakdown) -> dict[str, Any]:
    return {
        "output": {
            "reply": str(turn.get("first_token_reply") or ""),
            "status": str(turn.get("first_token_status") or ""),
            "detail": str(turn.get("first_token_detail") or ""),
        },
        "failed_hard_assertions": [
            _compact_failed_hard_result(item)
            for item in breakdown.hard_results
            if (not item.get("passed")) and _hard_result_lane(item) == "first_token"
        ],
        "failed_behavior_checks": [
            asdict(item)
            for item in breakdown.behavior_results
            if (not item.passed) and _behavior_result_lane(item) == "first_token"
        ],
    }


def _collect_main_agent_lane(turn: dict[str, Any], breakdown: ScoreBreakdown) -> dict[str, Any]:
    runtime_task_types = sorted(
        {
            str(item.get("task_type") or "")
            for item in list(turn.get("runtime_tasks_created") or [])
            if str(item.get("task_type") or "")
        }
    )
    main_reply = str(turn.get("main_reply") or "")
    full_reply = str(turn.get("reply") or "")
    return {
        "output": {
            "main_reply": main_reply,
            "full_reply": full_reply if full_reply != main_reply else "",
            "tools_called": list(turn.get("tools_called") or []),
            "runtime_task_types": runtime_task_types,
        },
        "failed_hard_assertions": [
            _compact_failed_hard_result(item)
            for item in breakdown.hard_results
            if (not item.get("passed")) and _hard_result_lane(item) == "main_agent"
        ],
        "failed_behavior_checks": [
            asdict(item)
            for item in breakdown.behavior_results
            if (not item.passed) and _behavior_result_lane(item) == "main_agent"
        ],
    }


def _compact_failed_hard_result(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "name": str(item.get("name") or ""),
        "detail": str(item.get("detail") or ""),
    }


def _hard_result_lane(item: dict[str, Any]) -> str:
    name = str(item.get("name") or "")
    if name.startswith("first_token_"):
        return "first_token"
    return "main_agent"


def _behavior_result_lane(item: BehaviorCheckResult) -> str:
    return "first_token" if item.field == "first_token_reply" else "main_agent"


def _focus_lanes(first_token_lane: dict[str, Any], main_agent_lane: dict[str, Any]) -> list[str]:
    focus: list[str] = []
    if (first_token_lane.get("failed_hard_assertions") or []) or (first_token_lane.get("failed_behavior_checks") or []):
        focus.append("first_token")
    if (main_agent_lane.get("failed_hard_assertions") or []) or (main_agent_lane.get("failed_behavior_checks") or []):
        focus.append("main_agent")
    return focus


def _stable_lanes(first_token_lane: dict[str, Any], main_agent_lane: dict[str, Any]) -> list[str]:
    stable: list[str] = []
    if not (first_token_lane.get("failed_hard_assertions") or []) and not (first_token_lane.get("failed_behavior_checks") or []):
        stable.append("first_token")
    if not (main_agent_lane.get("failed_hard_assertions") or []) and not (main_agent_lane.get("failed_behavior_checks") or []):
        stable.append("main_agent")
    return stable


def _truncate_text(text: str, limit: int) -> str:
    text = str(text or "")
    if len(text) <= limit:
        return text
    return text[:limit] + "\n...[truncated]..."


def _normalize_turn(turn: dict[str, Any]) -> dict[str, Any]:
    normalized = dict(turn)
    reply = str(normalized.get("reply") or normalized.get("reply_preview") or "")
    first_token_reply = str(normalized.get("first_token_reply") or "")
    main_reply = str(normalized.get("main_reply") or "")

    if not main_reply:
        main_reply = _extract_main_reply_from_state(normalized)
    if not main_reply and reply:
        main_reply = _strip_first_token_prefix(reply, first_token_reply)
    if not reply:
        reply = _join_reply(first_token_reply, main_reply)

    normalized["reply"] = reply
    normalized["main_reply"] = main_reply
    normalized["first_token_reply"] = first_token_reply
    return normalized


def _extract_main_reply_from_state(turn: dict[str, Any]) -> str:
    state_changes = turn.get("state_changes")
    if not isinstance(state_changes, dict):
        return ""
    session_delta = state_changes.get("session_delta")
    if not isinstance(session_delta, dict):
        return ""
    new_messages = session_delta.get("new_messages")
    if not isinstance(new_messages, list):
        return ""
    assistant_messages = [
        str(item.get("content") or "")
        for item in new_messages
        if isinstance(item, dict) and str(item.get("role") or "") == "assistant"
    ]
    if len(assistant_messages) >= 2:
        return "\n\n".join(text for text in assistant_messages[1:] if text).strip()
    if len(assistant_messages) == 1 and not str(turn.get("first_token_reply") or "").strip():
        return assistant_messages[0].strip()
    return ""


def _strip_first_token_prefix(reply: str, first_token_reply: str) -> str:
    reply_text = str(reply or "")
    opener = str(first_token_reply or "")
    if opener and reply_text.startswith(opener):
        return reply_text[len(opener) :].lstrip("\n").strip()
    return reply_text.strip()


def _join_reply(first_token_reply: str, main_reply: str) -> str:
    opener = str(first_token_reply or "").strip()
    main = str(main_reply or "").strip()
    if opener and main:
        return f"{opener}\n\n{main}"
    return opener or main


def _compact_turn(turn: dict[str, Any]) -> dict[str, Any]:
    return {
        "user": str(turn.get("user") or ""),
        "reply": str(turn.get("reply") or ""),
        "first_token_reply": str(turn.get("first_token_reply") or ""),
        "main_reply": str(turn.get("main_reply") or ""),
        "tools_called": list(turn.get("tools_called") or []),
        "runtime_tasks_created": list(turn.get("runtime_tasks_created") or []),
        "hard_assertions": list(turn.get("hard_assertions") or []),
    }
