"""Dataset and case loading for SimpleClaw GEPA runs."""

from __future__ import annotations

from copy import deepcopy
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
    check_type: str = "lexical"
    weight: float = 1.0
    any_of: tuple[str, ...] = ()
    all_of: tuple[str, ...] = ()
    none_of: tuple[str, ...] = ()
    min_len: int | None = None
    max_len: int | None = None
    prompt_fix_hint: str = ""
    positive_example: str = ""
    negative_example: str = ""


@dataclass(frozen=True)
class ExampleTurnSpec:
    id: str
    user_query: str
    media: tuple[str, ...] = ()
    phase: str = "measured"
    measure: bool = True
    hard_assertions: tuple[Any, ...] = ()
    behavior_checks: tuple[BehaviorCheckSpec, ...] = ()
    prompt_capture_chars: int = 50000
    wait_side_effects_s: float | None = None
    wait_until: tuple[Any, ...] = ()
    wait_until_timeout_s: float | None = None
    wait_until_interval_s: float | None = None


@dataclass(frozen=True)
class ExampleSpec:
    id: str
    user_query: str
    split: str = "dfeedback"
    contract: str = ""
    slots: dict[str, Any] = field(default_factory=dict)
    media: tuple[str, ...] = ()
    conversation_history: tuple[dict[str, str], ...] = ()
    runtime_state: dict[str, Any] = field(default_factory=dict)
    available_tools: tuple[str, ...] = ()
    turns: tuple[ExampleTurnSpec, ...] = ()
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
    prompt_surface: str = "app"
    device_id: str = ""
    device_code: str = ""
    wait_side_effects_s: float = 2.0
    target_score: float = 0.85
    prompt_candidates: tuple[PromptCandidateSpec, ...] = ()
    seed_docs: dict[str, str] = field(default_factory=dict)
    seed_from_snapshot: dict[str, Any] = field(default_factory=dict)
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
            "prompt_surface": self.prompt_surface,
            "device_id": self.device_id,
            "device_code": self.device_code,
            "wait_side_effects_s": self.wait_side_effects_s,
            "target_score": self.target_score,
            "project_root": str(self.project_root),
            "case_path": str(self.case_path),
            "prompt_candidates": [asdict(spec) for spec in self.prompt_candidates],
            "seed_docs": dict(self.seed_docs),
            "seed_from_snapshot": dict(self.seed_from_snapshot),
            "examples": [example_to_dict(item) for item in self.examples],
            "score_weights": asdict(self.score_weights),
        }

    def train_examples(self) -> tuple[ExampleSpec, ...]:
        return tuple(item for item in self.examples if item.split == "dfeedback")

    def val_examples(self) -> tuple[ExampleSpec, ...]:
        return tuple(item for item in self.examples if item.split == "dpareto")

    def holdout_examples(self) -> tuple[ExampleSpec, ...]:
        return tuple(item for item in self.examples if item.split in {"regression", "test"})


def example_to_dict(example: ExampleSpec) -> dict[str, Any]:
    data = asdict(example)
    data["media"] = list(example.media)
    data["turns"] = [
        {
            **asdict(turn),
            "media": list(turn.media),
            "hard_assertions": list(turn.hard_assertions),
            "behavior_checks": [asdict(item) for item in turn.behavior_checks],
            "wait_until": list(turn.wait_until),
        }
        for turn in example.turns
    ]
    data["rubric"] = list(example.rubric)
    data["editable_components"] = list(example.editable_components)
    data["hard_assertions"] = list(example.hard_assertions)
    data["behavior_checks"] = [asdict(item) for item in example.behavior_checks]
    return data


def load_case_file(path: str | Path) -> CaseSpec:
    case_path = Path(path).resolve()
    raw = yaml.safe_load(case_path.read_text(encoding="utf-8")) or {}
    raw = _resolve_contract_references(raw, case_path)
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
    from_snapshot = seed.get("from_snapshot") or {}

    return CaseSpec(
        id=str(raw["id"]),
        name=str(raw.get("name") or raw["id"]),
        objective=str(raw.get("objective") or "").strip(),
        background=str(raw.get("background") or "").strip(),
        project_root=project_root,
        case_path=case_path,
        agent=str(raw.get("agent") or "main"),
        initial_stage=str(raw.get("initial_stage") or "novice"),
        prompt_surface=str(raw.get("prompt_surface") or "app"),
        device_id=str(raw.get("device_id") or raw.get("deviceId") or ""),
        device_code=str(raw.get("device_code") or raw.get("deviceCode") or ""),
        wait_side_effects_s=float(raw.get("wait_side_effects_s") or 0),
        target_score=float(raw.get("target_score") or 0.85),
        prompt_candidates=prompt_candidates,
        seed_docs={str(key): str(value) for key, value in docs.items()},
        seed_from_snapshot=dict(from_snapshot) if isinstance(from_snapshot, dict) else {},
        examples=examples,
        score_weights=score_weights,
    )


def _parse_example(raw: dict[str, Any]) -> ExampleSpec:
    behavior_checks = tuple(_parse_behavior_check(item) for item in raw.get("behavior_checks") or [])
    turns = tuple(_parse_example_turn(item, index=index) for index, item in enumerate(raw.get("turns") or [], start=1))
    return ExampleSpec(
        id=str(raw["id"]),
        user_query=str(raw.get("user_query") or raw.get("user") or "").strip(),
        split=_normalize_split(str(raw.get("split") or "dfeedback").strip()),
        contract=str(raw.get("contract") or ""),
        slots=dict(raw.get("slots") or {}),
        media=tuple(
            str(item).strip()
            for item in (raw.get("media") or [])
            if str(item).strip()
        ),
        conversation_history=_parse_conversation_history(raw.get("conversation_history") or []),
        runtime_state=dict(raw.get("runtime_state") or {}),
        available_tools=tuple(str(item) for item in raw.get("available_tools") or []),
        turns=turns,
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


def _parse_example_turn(raw: dict[str, Any], *, index: int) -> ExampleTurnSpec:
    behavior_checks = tuple(_parse_behavior_check(item) for item in raw.get("behavior_checks") or [])
    return ExampleTurnSpec(
        id=str(raw.get("id") or f"turn_{index}"),
        user_query=str(raw.get("user_query") or raw.get("user") or "").strip(),
        media=tuple(
            str(item).strip()
            for item in (raw.get("media") or [])
            if str(item).strip()
        ),
        phase=str(raw.get("phase") or "measured"),
        measure=bool(raw.get("measure", True)),
        hard_assertions=tuple(raw.get("hard_assertions") or []),
        behavior_checks=behavior_checks,
        prompt_capture_chars=int(raw.get("prompt_capture_chars") or 50000),
        wait_side_effects_s=(
            None if raw.get("wait_side_effects_s") is None else float(raw.get("wait_side_effects_s"))
        ),
        wait_until=tuple(raw.get("wait_until") or []),
        wait_until_timeout_s=(
            None if raw.get("wait_until_timeout_s") is None else float(raw.get("wait_until_timeout_s"))
        ),
        wait_until_interval_s=(
            None if raw.get("wait_until_interval_s") is None else float(raw.get("wait_until_interval_s"))
        ),
    )


def _parse_behavior_check(raw: dict[str, Any]) -> BehaviorCheckSpec:
    return BehaviorCheckSpec(
        name=str(raw.get("name") or raw.get("ref")),
        field=str(raw["field"]),
        guidance=str(raw.get("guidance") or ""),
        check_type=str(raw.get("check_type") or raw.get("type") or "lexical"),
        weight=float(raw.get("weight") or 1.0),
        any_of=tuple(str(item) for item in raw.get("any_of") or []),
        all_of=tuple(str(item) for item in raw.get("all_of") or []),
        none_of=tuple(str(item) for item in raw.get("none_of") or []),
        min_len=None if raw.get("min_len") is None else int(raw["min_len"]),
        max_len=None if raw.get("max_len") is None else int(raw["max_len"]),
        prompt_fix_hint=str(raw.get("prompt_fix_hint") or ""),
        positive_example=str(raw.get("positive_example") or ""),
        negative_example=str(raw.get("negative_example") or ""),
    )


def _normalize_split(split: str) -> str:
    value = str(split or "").strip().lower()
    aliases = {
        "train": "dfeedback",
        "feedback": "dfeedback",
        "dfeedback": "dfeedback",
        "val": "dpareto",
        "valid": "dpareto",
        "validation": "dpareto",
        "pareto": "dpareto",
        "dpareto": "dpareto",
        "holdout": "regression",
        "regression": "regression",
        "test": "test",
    }
    return aliases.get(value, value or "dfeedback")


def _resolve_contract_references(raw: dict[str, Any], case_path: Path) -> dict[str, Any]:
    resolved = deepcopy(raw)
    registry = _load_contract_registry(resolved, case_path)
    if not registry["behavior_contracts"] and not registry["behavior_checks"]:
        return resolved

    examples: list[dict[str, Any]] = []
    for example in resolved.get("examples") or []:
        if not isinstance(example, dict):
            examples.append(example)
            continue
        examples.append(_resolve_example_contract(example, registry))
    resolved["examples"] = examples
    return resolved


def _load_contract_registry(raw: dict[str, Any], case_path: Path) -> dict[str, dict[str, Any]]:
    registry: dict[str, dict[str, Any]] = {
        "hard_assertions": {},
        "behavior_checks": {},
        "behavior_contracts": {},
    }

    for source in raw.get("contract_sources") or []:
        source_path = _resolve_source_path(case_path, str(source))
        source_raw = yaml.safe_load(source_path.read_text(encoding="utf-8")) or {}
        _merge_contract_registry(registry, source_raw)

    _merge_contract_registry(registry, raw)
    return registry


def _resolve_source_path(case_path: Path, source: str) -> Path:
    path = Path(source)
    if path.is_absolute():
        return path
    candidates = [
        (case_path.parent / path).resolve(),
        (case_path.parents[1] / path).resolve(),
        (case_path.parents[3] / path).resolve(),
    ]
    for candidate in candidates:
        if candidate.exists():
            return candidate
    return candidates[0]


def _merge_contract_registry(registry: dict[str, dict[str, Any]], raw: dict[str, Any]) -> None:
    hard_assertions = raw.get("hard_assertion_library") or raw.get("hard_assertions_library") or {}
    behavior_checks = raw.get("check_library") or raw.get("behavior_check_library") or {}
    behavior_contracts = raw.get("behavior_contracts") or {}
    for key, value in hard_assertions.items():
        registry["hard_assertions"][str(key)] = deepcopy(value)
    for key, value in behavior_checks.items():
        item = deepcopy(value)
        if isinstance(item, dict):
            item.setdefault("name", str(key))
        registry["behavior_checks"][str(key)] = item
    for key, value in behavior_contracts.items():
        item = deepcopy(value)
        if isinstance(item, dict):
            item.setdefault("id", str(key))
        registry["behavior_contracts"][str(key)] = item


def _resolve_example_contract(
    example: dict[str, Any],
    registry: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    contract_id = str(example.get("contract") or "")
    if not contract_id:
        return _resolve_inline_refs(example, registry)
    contract = registry["behavior_contracts"].get(contract_id)
    if not isinstance(contract, dict):
        raise ValueError(f"Unknown behavior contract: {contract_id}")

    slots = dict(contract.get("slots") or {})
    slots.update(dict(example.get("slots") or {}))
    contract = _apply_slots(contract, slots)
    example_with_slots = _apply_slots(example, slots)

    merged = deepcopy(example_with_slots)
    for key in ("expected_behavior", "expected_first_token_example", "expected_main_reply_example"):
        if not merged.get(key) and contract.get(key):
            merged[key] = contract[key]

    for key in ("editable_components", "rubric", "media", "available_tools"):
        if not merged.get(key) and contract.get(key):
            merged[key] = deepcopy(contract[key])

    for key in ("conversation_history", "runtime_state"):
        if not merged.get(key) and contract.get(key):
            merged[key] = deepcopy(contract[key])

    merged["hard_assertions"] = _apply_slots(
        _resolve_hard_assertions(
            list(contract.get("hard_assertions") or []) + list(merged.get("hard_assertions") or []),
            registry,
        ),
        slots,
    )
    merged["behavior_checks"] = _apply_slots(
        _resolve_behavior_checks(
            list(contract.get("checks") or contract.get("behavior_checks") or [])
            + list(merged.get("behavior_checks") or []),
            registry,
        ),
        slots,
    )
    if merged.get("turns"):
        merged["turns"] = [_apply_slots(_resolve_turn_refs(turn, registry), slots) for turn in merged["turns"]]
    return merged


def _resolve_inline_refs(
    example: dict[str, Any],
    registry: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    merged = deepcopy(example)
    if merged.get("hard_assertions"):
        merged["hard_assertions"] = _resolve_hard_assertions(merged["hard_assertions"], registry)
    if merged.get("behavior_checks"):
        merged["behavior_checks"] = _resolve_behavior_checks(merged["behavior_checks"], registry)
    if merged.get("turns"):
        merged["turns"] = [_resolve_turn_refs(turn, registry) for turn in merged["turns"]]
    return merged


def _resolve_turn_refs(
    turn: dict[str, Any],
    registry: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    merged = deepcopy(turn)
    if merged.get("hard_assertions"):
        merged["hard_assertions"] = _resolve_hard_assertions(merged["hard_assertions"], registry)
    if merged.get("behavior_checks"):
        merged["behavior_checks"] = _resolve_behavior_checks(merged["behavior_checks"], registry)
    return merged


def _resolve_hard_assertions(
    items: list[Any],
    registry: dict[str, dict[str, Any]],
) -> list[Any]:
    resolved: list[Any] = []
    for item in items:
        if isinstance(item, str):
            resolved.extend(_hard_assertion_ref(item, registry))
            continue
        if isinstance(item, dict) and set(item.keys()) == {"ref"}:
            resolved.extend(_hard_assertion_ref(str(item["ref"]), registry))
            continue
        resolved.append(deepcopy(item))
    return resolved


def _hard_assertion_ref(ref: str, registry: dict[str, dict[str, Any]]) -> list[Any]:
    value = registry["hard_assertions"].get(ref)
    if value is None:
        raise ValueError(f"Unknown hard assertion ref: {ref}")
    if isinstance(value, list):
        return deepcopy(value)
    return [deepcopy(value)]


def _resolve_behavior_checks(
    items: list[Any],
    registry: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    resolved: list[dict[str, Any]] = []
    for item in items:
        if isinstance(item, str):
            resolved.append(_behavior_check_ref(item, {}, registry))
            continue
        if isinstance(item, dict) and item.get("ref"):
            overrides = {key: value for key, value in item.items() if key != "ref"}
            resolved.append(_behavior_check_ref(str(item["ref"]), overrides, registry))
            continue
        resolved.append(deepcopy(item))
    return resolved


def _behavior_check_ref(
    ref: str,
    overrides: dict[str, Any],
    registry: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    base = registry["behavior_checks"].get(ref)
    if not isinstance(base, dict):
        raise ValueError(f"Unknown behavior check ref: {ref}")
    item = deepcopy(base)
    item.update(deepcopy(overrides))
    item.setdefault("name", ref)
    return item


def _apply_slots(value: Any, slots: dict[str, Any]) -> Any:
    if isinstance(value, dict):
        return {key: _apply_slots(item, slots) for key, item in value.items()}
    if isinstance(value, list):
        items: list[Any] = []
        for item in value:
            applied = _apply_slots(item, slots)
            if isinstance(applied, list):
                items.extend(applied)
            else:
                items.append(applied)
        return items
    if isinstance(value, str):
        return _apply_slots_to_text(value, slots)
    return value


def _apply_slots_to_text(text: str, slots: dict[str, Any]) -> Any:
    stripped = text.strip()
    if stripped.startswith("{{") and stripped.endswith("}}") and stripped.count("{{") == 1:
        key = stripped[2:-2].strip()
        if key in slots:
            return deepcopy(slots[key])
    result = text
    for key, slot_value in slots.items():
        if isinstance(slot_value, (list, dict)):
            continue
        result = result.replace("{{" + key + "}}", str(slot_value))
    return result


def _parse_conversation_history(raw: Any) -> tuple[dict[str, str], ...]:
    if not isinstance(raw, list):
        return ()
    items: list[dict[str, str]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        role = str(item.get("role") or "").strip()
        content = str(item.get("content") or item.get("text") or "").strip()
        if role and content:
            items.append({"role": role, "content": content})
    return tuple(items)
