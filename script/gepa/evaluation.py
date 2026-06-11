"""Real-evaluation harness for GEPA prompt optimization."""

from __future__ import annotations

import asyncio
import itertools
import json
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from script.gepa.bootstrap import ensure_repo_paths
from script.gepa.dataset import BehaviorCheckSpec, CaseSpec, ExampleSpec, ExampleTurnSpec
from script.gepa.overrides import apply_prompt_overrides

ensure_repo_paths()

import gepa.optimize_anything as oa
from script.runner.runner import run_scenario_dict


@dataclass
class BehaviorCheckResult:
    name: str
    field: str
    check_type: str
    passed: bool
    detail: str
    evidence: dict[str, Any]
    guidance: str
    prompt_fix_hint: str
    positive_example: str
    negative_example: str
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

        scenario = self._build_scenario(example)
        with apply_prompt_overrides(self.case, candidate):
            report = asyncio.run(
                run_scenario_dict(
                    scenario,
                    run_dir=eval_dir / "runner",
                    source=f"gepa:{self.case.id}:{example.id}",
                )
            )

        turns = [_normalize_turn(dict(item)) for item in (report.get("turns") or [])]
        if not turns:
            turns = [_normalize_turn({})]
        breakdown = self._score_turns(example, turns)
        side_info = self._build_side_info(candidate, example, turns, breakdown, opt_state=opt_state)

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
            "turn": _compact_turn(turns[-1]),
            "turns": [_compact_turn(turn) for turn in turns],
            "side_info": side_info,
        }
        (eval_dir / "summary.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return breakdown.total_score, side_info

    def _build_scenario(self, example: ExampleSpec) -> dict[str, Any]:
        if example.turns:
            scenario = self._build_multi_turn_scenario(example)
        else:
            scenario = self._build_single_turn_scenario(example)
        return self._apply_surface_context(scenario)

    def _build_seed(self) -> dict[str, Any]:
        """构建 scenario seed：始终带上 case 级 docs；若 case 配了 from_snapshot，
        则一并注入，让 runner 从真实租户克隆历史状态。"""
        seed: dict[str, Any] = {"docs": dict(self.case.seed_docs)}
        if self.case.seed_from_snapshot:
            seed["from_snapshot"] = dict(self.case.seed_from_snapshot)
        return seed

    def _apply_surface_context(self, scenario: dict[str, Any]) -> dict[str, Any]:
        """注入 case 级 surface / 设备上下文，使硬件端 case 能加载 device overlay 并启用设备工具。"""
        scenario["prompt_surface"] = self.case.prompt_surface
        if self.case.device_id:
            scenario["device_id"] = self.case.device_id
        if self.case.device_code:
            scenario["device_code"] = self.case.device_code
        return scenario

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
            "seed": self._build_seed(),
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

    def _build_multi_turn_scenario(self, example: ExampleSpec) -> dict[str, Any]:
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
            "seed": self._build_seed(),
            "turns": [self._build_scenario_turn(turn) for turn in example.turns],
        }

    def _build_scenario_turn(self, turn: ExampleTurnSpec) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "id": turn.id,
            "user": turn.user_query,
            "media": list(turn.media),
            "phase": turn.phase,
            "measure": turn.measure,
            "capture_prompt": True,
            "capture_prompt_chars": turn.prompt_capture_chars,
            "hard_assertions": list(turn.hard_assertions),
        }
        if turn.wait_side_effects_s is not None:
            payload["wait_side_effects_s"] = turn.wait_side_effects_s
        if turn.wait_until:
            payload["wait_until"] = list(turn.wait_until)
        if turn.wait_until_timeout_s is not None:
            payload["wait_until_timeout_s"] = turn.wait_until_timeout_s
        if turn.wait_until_interval_s is not None:
            payload["wait_until_interval_s"] = turn.wait_until_interval_s
        return payload

    def _score_turns(self, example: ExampleSpec, turns: list[dict[str, Any]]) -> ScoreBreakdown:
        if not example.turns:
            return self._score_turn(example.behavior_checks, turns[0])

        hard_results: list[dict[str, Any]] = []
        behavior_results: list[BehaviorCheckResult] = []
        for index, turn_spec in enumerate(example.turns, start=1):
            if not turn_spec.measure:
                continue
            turn = turns[index - 1] if index - 1 < len(turns) else {}
            hard_results.extend(list(turn.get("hard_assertions") or []))
            behavior_results.extend(
                self._eval_behavior_check(
                    check,
                    turn,
                    turn_index=index,
                    turn_id=turn_spec.id,
                    user_query=turn_spec.user_query,
                )
                for check in turn_spec.behavior_checks
            )
        return self._build_score_breakdown(hard_results, behavior_results)

    def _score_turn(
        self,
        behavior_checks: tuple[BehaviorCheckSpec, ...],
        turn: dict[str, Any],
    ) -> ScoreBreakdown:
        hard_results = list(turn.get("hard_assertions") or [])
        behavior_results = [self._eval_behavior_check(check, turn) for check in behavior_checks]
        return self._build_score_breakdown(hard_results, behavior_results)

    def _build_score_breakdown(
        self,
        hard_results: list[dict[str, Any]],
        behavior_results: list[BehaviorCheckResult],
    ) -> ScoreBreakdown:
        hard_total = len(hard_results)
        hard_passed = sum(1 for item in hard_results if item.get("passed"))
        hard_score = (hard_passed / hard_total) if hard_total else 1.0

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

    def _eval_behavior_check(
        self,
        check: BehaviorCheckSpec,
        turn: dict[str, Any],
        *,
        turn_index: int | None = None,
        turn_id: str = "",
        user_query: str = "",
    ) -> BehaviorCheckResult:
        value = _field_text(turn, check.field)
        failures: list[str] = []
        evidence: dict[str, Any] = {
            "field": check.field,
            "output_excerpt": _truncate_text(value, 600),
        }
        if turn_index is not None:
            evidence["turn_index"] = turn_index
            evidence["turn_id"] = turn_id
            evidence["user_query"] = user_query

        if check.any_of and not any(token in value for token in check.any_of):
            missing = list(check.any_of)
            evidence["missing_any_of"] = missing
            failures.append(f"missing any_of={missing}")
        elif check.any_of:
            evidence["matched_any_of"] = [token for token in check.any_of if token in value]
        if check.all_of:
            missing = [token for token in check.all_of if token not in value]
            if missing:
                evidence["missing_all_of"] = missing
                failures.append(f"missing all_of={missing}")
            else:
                evidence["matched_all_of"] = list(check.all_of)
        if check.none_of:
            present = [token for token in check.none_of if token in value]
            if present:
                evidence["forbidden_present"] = present
                failures.append(f"contains forbidden={present}")
        if check.min_len is not None and len(value) < check.min_len:
            evidence["length"] = len(value)
            evidence["min_len"] = check.min_len
            failures.append(f"len={len(value)} < min_len={check.min_len}")
        if check.max_len is not None and len(value) > check.max_len:
            evidence["length"] = len(value)
            evidence["max_len"] = check.max_len
            failures.append(f"len={len(value)} > max_len={check.max_len}")

        passed = not failures
        detail = "ok" if passed else "; ".join(failures)
        return BehaviorCheckResult(
            name=check.name,
            field=check.field,
            check_type=check.check_type,
            passed=passed,
            detail=detail,
            evidence=evidence,
            guidance=check.guidance,
            prompt_fix_hint=check.prompt_fix_hint or check.guidance,
            positive_example=check.positive_example,
            negative_example=check.negative_example,
            weight=check.weight,
        )

    def _build_side_info(
        self,
        candidate: dict[str, str],
        example: ExampleSpec,
        turns: list[dict[str, Any]],
        breakdown: ScoreBreakdown,
        *,
        opt_state: Any | None,
    ) -> dict[str, Any]:
        first_token_lane = _collect_first_token_lane(turns[-1], breakdown)
        main_agent_lane = _collect_main_agent_lane(turns[-1], breakdown)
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
                "turns": [
                    {
                        "id": turn.id,
                        "user_query": turn.user_query,
                        "media": list(turn.media),
                        "phase": turn.phase,
                        "measure": turn.measure,
                    }
                    for turn in example.turns
                ],
                "contract": example.contract,
                "slots": dict(example.slots),
                "media": list(example.media),
                "input_mode": _input_mode(example),
                "conversation_history": list(example.conversation_history),
                "runtime_state": dict(example.runtime_state),
                "available_tools": list(example.available_tools),
            },
            "Overall Scoring": {
                "total_score": breakdown.total_score,
                "hard_score": breakdown.hard_score,
                "behavior_score": breakdown.behavior_score,
                "formula": _scoring_formula(self.case, breakdown),
            },
            "Evaluator Result": {
                "failed_checks": _collect_failed_checks(first_token_lane, main_agent_lane),
                "feedback_text": _feedback_text(example, first_token_lane, main_agent_lane),
                "target_components": _target_components_for_feedback(
                    self.case,
                    example,
                    first_token_lane,
                    main_agent_lane,
                ),
            },
            "Optimization State": {
                "step": getattr(opt_state, "i", None),
                "total_num_evals": getattr(opt_state, "total_num_evals", None),
            },
            **component_specific,
        }


def _scoring_formula(case: CaseSpec, breakdown: ScoreBreakdown) -> dict[str, Any]:
    hard_total = len(breakdown.hard_results)
    hard_passed = sum(1 for item in breakdown.hard_results if item.get("passed"))
    behavior_total_weight = sum(item.weight for item in breakdown.behavior_results)
    behavior_pass_weight = sum(item.weight for item in breakdown.behavior_results if item.passed)
    total_weight = case.score_weights.hard + case.score_weights.behavior
    return {
        "formula": "total = (hard_weight * hard_score + behavior_weight * behavior_score) / (hard_weight + behavior_weight)",
        "hard_weight": case.score_weights.hard,
        "behavior_weight": case.score_weights.behavior,
        "hard_score": f"{hard_passed}/{hard_total}" if hard_total else "1.0(no hard assertions)",
        "behavior_score": f"{round(behavior_pass_weight, 4)}/{round(behavior_total_weight, 4)} weighted",
        "total_weight": total_weight,
        "total_score": breakdown.total_score,
    }


def _collect_failed_checks(
    first_token_lane: dict[str, Any],
    main_agent_lane: dict[str, Any],
) -> list[dict[str, Any]]:
    failed: list[dict[str, Any]] = []
    for lane, payload in (("first_token", first_token_lane), ("main_agent", main_agent_lane)):
        for item in payload.get("failed_hard_assertions") or []:
            failed.append(
                {
                    "lane": lane,
                    "kind": "hard",
                    "name": item.get("name"),
                    "detail": item.get("detail"),
                    "evidence": item.get("evidence") or {},
                }
            )
        for item in payload.get("failed_behavior_checks") or []:
            failed.append(
                {
                    "lane": lane,
                    "kind": "behavior",
                    "check_type": item.get("check_type"),
                    "name": item.get("name"),
                    "field": item.get("field"),
                    "detail": item.get("detail"),
                    "evidence": item.get("evidence") or {},
                    "guidance": item.get("guidance"),
                    "prompt_fix_hint": item.get("prompt_fix_hint"),
                    "positive_example": item.get("positive_example"),
                    "negative_example": item.get("negative_example"),
                    "weight": item.get("weight"),
                }
            )
    return failed


def _feedback_text(
    example: ExampleSpec,
    first_token_lane: dict[str, Any],
    main_agent_lane: dict[str, Any],
) -> str:
    failed = _collect_failed_checks(first_token_lane, main_agent_lane)
    if not failed:
        return (
            f"Example {example.id} passed. Keep the current behavior for this input; "
            "do not add sample-specific wording."
        )

    lines = [
        f"Example {example.id} failed {len(failed)} check(s).",
        f"Expected behavior: {example.expected_behavior or '(not specified)'}",
    ]
    for item in failed[:8]:
        lane = item.get("lane")
        name = item.get("name")
        detail = item.get("detail")
        evidence = item.get("evidence") or {}
        excerpt = str(evidence.get("output_excerpt") or "")
        guidance = str(item.get("guidance") or "")
        hint = str(item.get("prompt_fix_hint") or "")
        lines.append(f"- [{lane}] {name}: {detail}")
        if excerpt:
            lines.append(f"  Evidence: {excerpt}")
        if guidance:
            lines.append(f"  Guidance: {guidance}")
        if hint and hint != guidance:
            lines.append(f"  Prompt fix hint: {hint}")
    if len(failed) > 8:
        lines.append(f"- ... {len(failed) - 8} more failed checks omitted from feedback_text.")
    return "\n".join(lines)


def _target_components_for_feedback(
    case: CaseSpec,
    example: ExampleSpec,
    first_token_lane: dict[str, Any],
    main_agent_lane: dict[str, Any],
) -> list[str]:
    editable = list(example.editable_components) or [spec.id for spec in case.prompt_candidates]
    lane_map = _editable_components_by_lane(case, example)
    targets: list[str] = []
    if (first_token_lane.get("failed_hard_assertions") or first_token_lane.get("failed_behavior_checks")):
        targets.extend(item for item in lane_map["first_token"] if item in editable)
    if (main_agent_lane.get("failed_hard_assertions") or main_agent_lane.get("failed_behavior_checks")):
        targets.extend(item for item in lane_map["main_agent"] if item in editable)
    return sorted(set(targets))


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
    return {
        "Component": {
            "id": component_id,
            "role": component_role,
            "lane": lane,
            "edit_scope": _component_edit_scope(component_id),
        },
        "Task": {
            "user_query": example.user_query,
            "contract": example.contract,
            "slots": dict(example.slots),
            "media": list(example.media),
            "input_mode": _input_mode(example),
            "conversation_history": list(example.conversation_history),
            "runtime_state": dict(example.runtime_state),
            "available_tools": list(example.available_tools),
            "expected_behavior": example.expected_behavior,
            "rubric": _component_rubric(component_id, example),
        },
        "Current Lane Diagnosis": lane_payload,
        "Prompt Optimization Hint": {
            "target_this_component": bool(
                lane_payload.get("failed_hard_assertions") or lane_payload.get("failed_behavior_checks")
            ),
            "fix_hints": _failed_prompt_fix_hints(lane_payload),
            "avoid_overfitting": "Do not copy a gold answer. Extract a general behavior rule that applies beyond this example.",
        },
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


def _failed_prompt_fix_hints(lane_payload: dict[str, Any]) -> list[str]:
    hints: list[str] = []
    for item in lane_payload.get("failed_behavior_checks") or []:
        hint = str(item.get("prompt_fix_hint") or item.get("guidance") or "").strip()
        if hint:
            hints.append(hint)
    for item in lane_payload.get("failed_hard_assertions") or []:
        detail = str(item.get("detail") or "").strip()
        if detail:
            hints.append(f"Fix hard assertion failure: {detail}")
    return list(dict.fromkeys(hints))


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
