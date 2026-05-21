"""Dataset and case loading for SimpleClaw GEPA runs."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import yaml


@dataclass(frozen=True)
class PromptCandidateSpec:
    id: str
    path: str
    role: str = ""


@dataclass(frozen=True)
class BehaviorCheckSpec:
    name: str
    field: str
    guidance: str = ""
    weight: float = 1.0
    any_of: tuple[str, ...] = ()
    all_of: tuple[str, ...] = ()
    none_of: tuple[str, ...] = ()
    min_len: int | None = None
    max_len: int | None = None


@dataclass(frozen=True)
class ExampleSpec:
    id: str
    user_query: str
    media: tuple[str, ...] = ()
    expected_behavior: str = ""
    expected_first_token_example: str = ""
    expected_main_reply_example: str = ""
    rubric: tuple[str, ...] = ()
    hard_assertions: tuple[Any, ...] = ()
    behavior_checks: tuple[BehaviorCheckSpec, ...] = ()
    editable_components: tuple[str, ...] = ()
    prompt_capture_chars: int = 50000
    wait_side_effects_s: float | None = None


@dataclass(frozen=True)
class ScoreWeights:
    hard: float = 0.7
    behavior: float = 0.3


@dataclass(frozen=True)
class CaseSpec:
    id: str
    name: str
    objective: str
    background: str
    project_root: Path
    case_path: Path
    agent: str = "main"
    initial_stage: str = "novice"
    wait_side_effects_s: float = 2.0
    target_score: float = 0.85
    prompt_candidates: tuple[PromptCandidateSpec, ...] = ()
    seed_docs: dict[str, str] = field(default_factory=dict)
    examples: tuple[ExampleSpec, ...] = ()
    score_weights: ScoreWeights = field(default_factory=ScoreWeights)

    def resolve_prompt_path(self, spec: PromptCandidateSpec) -> Path:
        return (self.project_root / spec.path).resolve()

    def load_seed_candidate(self) -> dict[str, str]:
        candidate: dict[str, str] = {}
        for spec in self.prompt_candidates:
            text = self.resolve_prompt_path(spec).read_text(encoding="utf-8").strip()
            candidate[spec.id] = text
        return candidate

    def prompt_manifest(self) -> list[dict[str, str]]:
        return [
            {
                "id": spec.id,
                "path": spec.path,
                "role": spec.role,
            }
            for spec in self.prompt_candidates
        ]

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "objective": self.objective,
            "background": self.background,
            "agent": self.agent,
            "initial_stage": self.initial_stage,
            "wait_side_effects_s": self.wait_side_effects_s,
            "target_score": self.target_score,
            "project_root": str(self.project_root),
            "case_path": str(self.case_path),
            "prompt_candidates": [asdict(spec) for spec in self.prompt_candidates],
            "seed_docs": dict(self.seed_docs),
            "examples": [example_to_dict(item) for item in self.examples],
            "score_weights": asdict(self.score_weights),
        }


def example_to_dict(example: ExampleSpec) -> dict[str, Any]:
    data = asdict(example)
    data["media"] = list(example.media)
    data["rubric"] = list(example.rubric)
    data["editable_components"] = list(example.editable_components)
    data["hard_assertions"] = list(example.hard_assertions)
    data["behavior_checks"] = [asdict(item) for item in example.behavior_checks]
    return data


def load_case_file(path: str | Path) -> CaseSpec:
    case_path = Path(path).resolve()
    raw = yaml.safe_load(case_path.read_text(encoding="utf-8")) or {}
    project_root = case_path.parents[3]

    prompt_candidates = tuple(
        PromptCandidateSpec(
            id=str(item["id"]),
            path=str(item["path"]),
            role=str(item.get("role") or ""),
        )
        for item in raw.get("prompt_candidates") or []
    )

    examples = tuple(_parse_example(item) for item in raw.get("examples") or [])
    score_weights_raw = raw.get("score_weights") or {}
    score_weights = ScoreWeights(
        hard=float(score_weights_raw.get("hard", 0.7)),
        behavior=float(score_weights_raw.get("behavior", 0.3)),
    )

    seed = raw.get("seed") or {}
    docs = seed.get("docs") or {}

    return CaseSpec(
        id=str(raw["id"]),
        name=str(raw.get("name") or raw["id"]),
        objective=str(raw.get("objective") or "").strip(),
        background=str(raw.get("background") or "").strip(),
        project_root=project_root,
        case_path=case_path,
        agent=str(raw.get("agent") or "main"),
        initial_stage=str(raw.get("initial_stage") or "novice"),
        wait_side_effects_s=float(raw.get("wait_side_effects_s") or 0),
        target_score=float(raw.get("target_score") or 0.85),
        prompt_candidates=prompt_candidates,
        seed_docs={str(key): str(value) for key, value in docs.items()},
        examples=examples,
        score_weights=score_weights,
    )


def _parse_example(raw: dict[str, Any]) -> ExampleSpec:
    behavior_checks = tuple(_parse_behavior_check(item) for item in raw.get("behavior_checks") or [])
    return ExampleSpec(
        id=str(raw["id"]),
        user_query=str(raw.get("user_query") or raw.get("user") or "").strip(),
        media=tuple(
            str(item).strip()
            for item in (raw.get("media") or [])
            if str(item).strip()
        ),
        expected_behavior=str(raw.get("expected_behavior") or "").strip(),
        expected_first_token_example=str(raw.get("expected_first_token_example") or "").strip(),
        expected_main_reply_example=str(raw.get("expected_main_reply_example") or "").strip(),
        rubric=tuple(str(item) for item in raw.get("rubric") or []),
        hard_assertions=tuple(raw.get("hard_assertions") or []),
        behavior_checks=behavior_checks,
        editable_components=tuple(str(item) for item in raw.get("editable_components") or []),
        prompt_capture_chars=int(raw.get("prompt_capture_chars") or 50000),
        wait_side_effects_s=(
            None if raw.get("wait_side_effects_s") is None else float(raw.get("wait_side_effects_s"))
        ),
    )


def _parse_behavior_check(raw: dict[str, Any]) -> BehaviorCheckSpec:
    return BehaviorCheckSpec(
        name=str(raw["name"]),
        field=str(raw["field"]),
        guidance=str(raw.get("guidance") or ""),
        weight=float(raw.get("weight") or 1.0),
        any_of=tuple(str(item) for item in raw.get("any_of") or []),
        all_of=tuple(str(item) for item in raw.get("all_of") or []),
        none_of=tuple(str(item) for item in raw.get("none_of") or []),
        min_len=None if raw.get("min_len") is None else int(raw["min_len"]),
        max_len=None if raw.get("max_len") is None else int(raw["max_len"]),
    )
