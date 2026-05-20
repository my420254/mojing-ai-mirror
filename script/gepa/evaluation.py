"""Scoring and reporting utilities for SimpleClaw prompt experiments."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class ScoreConfig:
    measured_only: bool = True
    include_soft_checks: bool = False


def evaluate_runner_output(
    *,
    scenario_path: str,
    runner_output: dict[str, Any],
    repeat: int,
    config: ScoreConfig,
) -> dict[str, Any]:
    turns = _selected_turns(runner_output.get("turns") or [], measured_only=config.measured_only)
    turn_scores = [_score_turn(turn, include_soft_checks=config.include_soft_checks) for turn in turns]
    failed_turns = [
        _failed_turn(turn, score)
        for turn, score in zip(turns, turn_scores)
        if turn.get("error") or score["failed_hard"] or (config.include_soft_checks and score["failed_soft"])
    ]
    hard_total = sum(item["hard_total"] for item in turn_scores)
    hard_passed = sum(item["hard_passed"] for item in turn_scores)
    soft_total = sum(item["soft_total"] for item in turn_scores)
    soft_passed = sum(item["soft_passed"] for item in turn_scores)
    score = _mean([float(item["score"]) for item in turn_scores], default=1.0 if not turns else 0.0)

    return {
        "scenario_path": scenario_path,
        "scenario_id": runner_output.get("scenario"),
        "agent": runner_output.get("agent"),
        "repeat": repeat,
        "verdict": runner_output.get("verdict"),
        "score": round(score, 4),
        "hard": {
            "passed": hard_passed,
            "total": hard_total,
            "pass_rate": round(hard_passed / hard_total, 4) if hard_total else None,
        },
        "soft": {
            "passed": soft_passed,
            "total": soft_total,
            "pass_rate": round(soft_passed / soft_total, 4) if soft_total else None,
        },
        "turn_scores": turn_scores,
        "failed_turns": failed_turns,
        "tools_called": _collect_tools_called(turns),
        "attention_sources": _collect_attention_sources(turns),
        "report_path": runner_output.get("report_path"),
    }


def evaluate_crash(*, scenario_path: str, repeat: int, error: str) -> dict[str, Any]:
    return {
        "scenario_path": scenario_path,
        "scenario_id": None,
        "agent": None,
        "repeat": repeat,
        "verdict": "ERROR",
        "score": 0.0,
        "hard": {"passed": 0, "total": 1, "pass_rate": 0.0},
        "soft": {"passed": 0, "total": 0, "pass_rate": None},
        "turn_scores": [],
        "failed_turns": [{
            "turn": None,
            "phase": None,
            "user": "",
            "reply_preview": "",
            "error": error,
            "failed_hard": [{"name": "scenario_error", "detail": error}],
            "failed_soft": [],
            "tools_called": [],
            "tools": [],
            "attention": [],
            "likely_components": ["runner", "environment"],
        }],
        "tools_called": [],
        "attention_sources": [],
        "report_path": None,
    }


def summarize_run(evaluations: list[dict[str, Any]]) -> dict[str, Any]:
    scores = [float(item.get("score") or 0.0) for item in evaluations]
    failures = [item for item in evaluations if _is_failed(item)]
    stability = _stability_by_scenario(evaluations)
    return {
        "run_count": len(evaluations),
        "scenario_count": len(stability),
        "pass_count": len(evaluations) - len(failures),
        "fail_count": len(failures),
        "mean_score": round(_mean(scores, default=0.0), 4),
        "min_score": round(min(scores), 4) if scores else None,
        "max_score": round(max(scores), 4) if scores else None,
        "stability": stability,
        "failed_scenarios": [
            {
                "scenario_path": item.get("scenario_path"),
                "scenario_id": item.get("scenario_id"),
                "repeat": item.get("repeat"),
                "score": item.get("score"),
                "failed_turn_count": len(item.get("failed_turns") or []),
            }
            for item in failures
        ],
    }


def failed_cases(evaluations: list[dict[str, Any]]) -> list[dict[str, Any]]:
    cases: list[dict[str, Any]] = []
    for item in evaluations:
        for turn in item.get("failed_turns") or []:
            cases.append({
                "scenario_path": item.get("scenario_path"),
                "scenario_id": item.get("scenario_id"),
                "agent": item.get("agent"),
                "repeat": item.get("repeat"),
                "score": item.get("score"),
                **turn,
            })
    return cases


def _selected_turns(turns: list[Any], *, measured_only: bool) -> list[dict[str, Any]]:
    normalized = [turn for turn in turns if isinstance(turn, dict)]
    if not measured_only:
        return normalized
    measured = [turn for turn in normalized if bool(turn.get("measure"))]
    return measured or normalized


def _score_turn(turn: dict[str, Any], *, include_soft_checks: bool) -> dict[str, Any]:
    hard = _checks(turn.get("hard_assertions"))
    soft = _checks(turn.get("soft_checks"))
    hard_score = _pass_rate(hard, default=0.0 if turn.get("error") else 1.0)
    if include_soft_checks and soft:
        score = (0.8 * hard_score) + (0.2 * _pass_rate(soft, default=1.0))
    else:
        score = hard_score
    return {
        "turn": turn.get("turn"),
        "phase": turn.get("phase"),
        "measure": bool(turn.get("measure")),
        "score": round(score, 4),
        "hard_passed": sum(1 for item in hard if item.get("passed")),
        "hard_total": len(hard),
        "soft_passed": sum(1 for item in soft if item.get("passed")),
        "soft_total": len(soft),
        "failed_hard": [item for item in hard if not item.get("passed")],
        "failed_soft": [item for item in soft if not item.get("passed")],
    }


def _failed_turn(turn: dict[str, Any], score: dict[str, Any]) -> dict[str, Any]:
    attention = _attention_packets(turn)
    return {
        "turn": turn.get("turn"),
        "phase": turn.get("phase"),
        "user": turn.get("user") or "",
        "reply_preview": turn.get("reply_preview") or "",
        "error": turn.get("error"),
        "failed_hard": _clean_checks(score.get("failed_hard") or []),
        "failed_soft": _clean_checks(score.get("failed_soft") or []),
        "tools_called": turn.get("tools_called") or [],
        "tools": turn.get("tools") or [],
        "attention": attention,
        "likely_components": _likely_components(turn, score, attention),
    }


def _checks(value: Any) -> list[dict[str, Any]]:
    return [item for item in value or [] if isinstance(item, dict)]


def _clean_checks(checks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{"name": item.get("name"), "detail": item.get("detail") or ""} for item in checks]


def _pass_rate(checks: list[dict[str, Any]], *, default: float) -> float:
    if not checks:
        return default
    return sum(1 for item in checks if item.get("passed")) / len(checks)


def _mean(values: list[float], *, default: float) -> float:
    if not values:
        return default
    return sum(values) / len(values)


def _is_failed(evaluation: dict[str, Any]) -> bool:
    return bool(evaluation.get("failed_turns")) or evaluation.get("verdict") not in {"PASS", None}


def _stability_by_scenario(evaluations: list[dict[str, Any]]) -> list[dict[str, Any]]:
    grouped: dict[str, list[dict[str, Any]]] = {}
    for item in evaluations:
        grouped.setdefault(str(item.get("scenario_path") or ""), []).append(item)

    out: list[dict[str, Any]] = []
    for scenario_path, items in grouped.items():
        pass_count = sum(1 for item in items if not _is_failed(item))
        run_count = len(items)
        scores = [float(item.get("score") or 0.0) for item in items]
        if pass_count == run_count:
            status = "stable_pass"
        elif pass_count == 0:
            status = "stable_fail"
        else:
            status = "flaky"
        out.append({
            "scenario_path": scenario_path,
            "scenario_id": items[0].get("scenario_id"),
            "status": status,
            "pass_count": pass_count,
            "run_count": run_count,
            "mean_score": round(_mean(scores, default=0.0), 4),
            "scores": [round(score, 4) for score in scores],
        })
    return out


def _collect_tools_called(turns: list[dict[str, Any]]) -> list[str]:
    names: list[str] = []
    for turn in turns:
        for name in turn.get("tools_called") or []:
            if name not in names:
                names.append(str(name))
    return names


def _collect_attention_sources(turns: list[dict[str, Any]]) -> list[str]:
    sources: list[str] = []
    for turn in turns:
        for packet in _attention_packets(turn):
            source = str(packet.get("source") or "")
            if source and source not in sources:
                sources.append(source)
    return sources


def _attention_packets(turn: dict[str, Any]) -> list[dict[str, Any]]:
    packets: list[dict[str, Any]] = []
    for capture in turn.get("attention") or []:
        if not isinstance(capture, dict):
            continue
        for packet in capture.get("packets") or []:
            if isinstance(packet, dict):
                packets.append(packet)
    if packets:
        return packets
    for capture in turn.get("prompt") or []:
        if not isinstance(capture, dict):
            continue
        for packet in capture.get("attention_packets") or []:
            if isinstance(packet, dict) and packet.get("emitted"):
                packets.append(packet)
    return packets


def _likely_components(
    turn: dict[str, Any],
    score: dict[str, Any],
    attention: list[dict[str, Any]],
) -> list[str]:
    failed = (score.get("failed_hard") or []) + (score.get("failed_soft") or [])
    text = " ".join(
        f"{item.get('name') or ''} {item.get('detail') or ''}"
        for item in failed
        if isinstance(item, dict)
    )
    tools_called = " ".join(str(name) for name in turn.get("tools_called") or [])
    sources = {str(packet.get("source") or "") for packet in attention}
    components: list[str] = []

    if "tool_called" in text or "not_tool_called" in text or tools_called:
        components.append("TOOL.md")
    if "image_upload_state" in sources or "analyze_image" in text or "analyze_image" in tools_called:
        components.append("provider.image_upload_attention")
    if "evidence_retrieval_hint" in sources or "retrieve_evidence" in text or "retrieve_evidence" in tools_called:
        components.append("provider.evidence_attention")
    if "deep_report_gate_state" in sources or "deep_report" in text or "deep_report" in tools_called:
        components.append("provider.deep_report_gate_attention")
    if "skincare_cabinet_runtime_task" in sources or "skincare_cabinet" in text or "load_skill" in text:
        components.append("provider.skincare_cabinet_attention")
    if not components:
        components.append("Agent.md")
    return components
