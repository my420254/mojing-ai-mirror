"""Artifacts and diagnostics callbacks for SimpleClaw GEPA runs."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any


class ProposalArtifactsCallback:
    """Persist intermediate GEPA proposal artifacts for human review."""

    def __init__(self, run_dir: Path, prompt_paths: dict[str, str]) -> None:
        self.run_dir = Path(run_dir)
        self.prompt_paths = dict(prompt_paths)
        self.base_dir = self.run_dir / "proposal_drafts"
        self.base_dir.mkdir(parents=True, exist_ok=True)
        self._parent_candidates: dict[int, dict[str, str]] = {}

    def on_candidate_selected(self, event: dict[str, Any]) -> None:
        iteration = int(event["iteration"])
        iter_dir = self._iter_dir(iteration)
        metadata = {
            "iteration": iteration,
            "selected_candidate_idx": event.get("candidate_idx"),
            "selected_score": event.get("score"),
        }
        self._write_json(iter_dir / "selected_candidate.json", metadata)

    def on_reflective_dataset_built(self, event: dict[str, Any]) -> None:
        iteration = int(event["iteration"])
        iter_dir = self._iter_dir(iteration)
        payload = {
            "iteration": iteration,
            "candidate_idx": event.get("candidate_idx"),
            "components": list(event.get("components") or []),
            "dataset": event.get("dataset") or {},
        }
        self._write_json(iter_dir / "reflective_dataset.json", payload)

    def on_proposal_start(self, event: dict[str, Any]) -> None:
        iteration = int(event["iteration"])
        iter_dir = self._iter_dir(iteration)
        parent_candidate = dict(event.get("parent_candidate") or {})
        self._parent_candidates[iteration] = parent_candidate
        payload = {
            "iteration": iteration,
            "components": list(event.get("components") or []),
        }
        self._write_json(iter_dir / "proposal_start.json", payload)
        self._write_candidate_tree(iter_dir / "parent_candidate", parent_candidate)

    def on_proposal_end(self, event: dict[str, Any]) -> None:
        iteration = int(event["iteration"])
        iter_dir = self._iter_dir(iteration)
        new_instructions = dict(event.get("new_instructions") or {})
        prompts = dict(event.get("prompts") or {})
        raw_outputs = dict(event.get("raw_lm_outputs") or {})
        parent_candidate = dict(self._parent_candidates.get(iteration) or {})
        draft_candidate = dict(parent_candidate)
        draft_candidate.update(new_instructions)

        self._write_json(
            iter_dir / "proposal_end.json",
            {
                "iteration": iteration,
                "updated_components": sorted(new_instructions.keys()),
            },
        )
        self._write_json(iter_dir / "new_instructions.json", new_instructions)
        self._write_json(iter_dir / "raw_lm_outputs.json", raw_outputs)
        self._write_candidate_tree(iter_dir / "draft_candidate", draft_candidate)

        prompts_dir = iter_dir / "prompts"
        prompts_dir.mkdir(parents=True, exist_ok=True)
        for component, prompt in prompts.items():
            target = prompts_dir / f"{component}.txt"
            if isinstance(prompt, str):
                target.write_text(prompt, encoding="utf-8")
            else:
                target.write_text(json.dumps(prompt, ensure_ascii=False, indent=2), encoding="utf-8")

    def on_candidate_accepted(self, event: dict[str, Any]) -> None:
        iteration = int(event["iteration"])
        iter_dir = self._iter_dir(iteration)
        self._write_json(
            iter_dir / "decision.json",
            {
                "iteration": iteration,
                "accepted": True,
                "new_candidate_idx": event.get("new_candidate_idx"),
                "new_score": event.get("new_score"),
                "parent_ids": list(event.get("parent_ids") or []),
            },
        )

    def on_candidate_rejected(self, event: dict[str, Any]) -> None:
        iteration = int(event["iteration"])
        iter_dir = self._iter_dir(iteration)
        self._write_json(
            iter_dir / "decision.json",
            {
                "iteration": iteration,
                "accepted": False,
                "old_score": event.get("old_score"),
                "new_score": event.get("new_score"),
                "reason": event.get("reason"),
            },
        )

    def on_iteration_end(self, event: dict[str, Any]) -> None:
        iteration = int(event["iteration"])
        iter_dir = self._iter_dir(iteration)
        status = {
            "iteration": iteration,
            "proposal_accepted": bool(event.get("proposal_accepted")),
        }
        self._write_json(iter_dir / "iteration_end.json", status)

    def on_error(self, event: dict[str, Any]) -> None:
        iteration = int(event["iteration"])
        iter_dir = self._iter_dir(iteration)
        payload = {
            "iteration": iteration,
            "exception": repr(event.get("exception")),
            "will_continue": bool(event.get("will_continue")),
        }
        self._write_json(iter_dir / "error.json", payload)

    def _iter_dir(self, iteration: int) -> Path:
        path = self.base_dir / f"iter_{iteration:03d}"
        path.mkdir(parents=True, exist_ok=True)
        return path

    def _write_candidate_tree(self, base_dir: Path, candidate: dict[str, str]) -> None:
        for component, relative_path in self.prompt_paths.items():
            content = candidate.get(component)
            if content is None:
                continue
            target = base_dir / relative_path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(str(content), encoding="utf-8")

    @staticmethod
    def _write_json(path: Path, payload: Any) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
