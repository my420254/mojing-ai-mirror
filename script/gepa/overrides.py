"""In-memory prompt overrides for real SimpleClaw scenario runs."""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, Mapping

from script.gepa.bootstrap import ensure_repo_paths
from script.gepa.dataset import CaseSpec

ensure_repo_paths()


def _normalize_relpath(project_root: Path, path: Path) -> str:
    return path.resolve().relative_to(project_root).as_posix()


@contextmanager
def apply_prompt_overrides(case: CaseSpec, candidate: Mapping[str, str]) -> Iterator[None]:
    from Mojing import config as config_module
    from Mojing.agent import first_token as first_token_module
    from Mojing.agent import main_agent as main_agent_module

    component_by_relpath = {
        _normalize_relpath(case.project_root, case.resolve_prompt_path(spec)): spec.id
        for spec in case.prompt_candidates
    }

    original_config_loader = config_module.load_stable_sections
    original_main_loader = main_agent_module.load_stable_sections
    original_first_token_loader = first_token_module._load_prompt

    def _read_path(path: Path) -> str:
        relpath = _normalize_relpath(case.project_root, path)
        component_id = component_by_relpath.get(relpath)
        if component_id is not None and component_id in candidate:
            return str(candidate[component_id]).strip()
        if not path.exists():
            return ""
        return path.read_text(encoding="utf-8").strip()

    def _patched_load_stable_sections(stage: str = "novice", prompt_surface: str = "app") -> list[str]:
        sections: list[str] = []
        surface = str(prompt_surface or "app").strip().lower()

        if surface == "device":
            for name in config_module._DEVICE_PROMPT_FILES:
                content = _read_path(config_module._DEVICE_PROMPT_DIR / name)
                if content:
                    sections.append(content)
            compliance = _read_path(config_module._WORKSPACE / config_module._COMPLIANCE_FILE)
            if compliance:
                sections.append(compliance)
            stage_name = config_module._safe_stage_name(stage)
            journey_path = config_module._DEVICE_JOURNEY_DIR / f"{stage_name}.md"
            if not journey_path.exists():
                journey_path = config_module._DEVICE_JOURNEY_DIR / "novice.md"
            journey_content = _read_path(journey_path)
            if journey_content:
                sections.append(journey_content)
            return sections

        for name in config_module._APP_PROMPT_FILES:
            content = _read_path(config_module._WORKSPACE / name)
            if content:
                sections.append(content)

        compliance = _read_path(config_module._WORKSPACE / config_module._COMPLIANCE_FILE)
        if compliance:
            sections.append(compliance)

        journey_content = _read_path(config_module._JOURNEY_DIR / f"{stage}.md")
        if journey_content:
            sections.append(journey_content)
        return sections

    def _patched_load_first_token_prompt(agent_lane: str = "main", prompt_surface: str = "app") -> str:
        path = first_token_module._prompt_path_for_lane(agent_lane, prompt_surface)
        return _read_path(path)

    config_module.load_stable_sections = _patched_load_stable_sections
    main_agent_module.load_stable_sections = _patched_load_stable_sections
    first_token_module._load_prompt = _patched_load_first_token_prompt
    try:
        yield
    finally:
        config_module.load_stable_sections = original_config_loader
        main_agent_module.load_stable_sections = original_main_loader
        first_token_module._load_prompt = original_first_token_loader
