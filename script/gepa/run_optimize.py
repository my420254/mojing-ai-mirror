"""Optimize a small SimpleClaw prompt set with GEPA optimize_anything."""

from __future__ import annotations

import argparse
import json
import os
from datetime import datetime
from pathlib import Path
from typing import Any

from script.gepa.bootstrap import ensure_repo_paths
from script.gepa.callbacks import ProposalArtifactsCallback
from script.gepa.dataset import load_case_file
from script.gepa.evaluation import PromptOptimizationEvaluator
from script.gepa.reflection import KimiStreamingReflectionLM, LoggedReflectionLM

ensure_repo_paths()

from gepa.optimize_anything import EngineConfig, GEPAConfig, ReflectionConfig, optimize_anything
from gepa.utils.stop_condition import NoImprovementStopper, ScoreThresholdStopper


def main() -> None:
    parser = argparse.ArgumentParser(description="Run GEPA optimize_anything for SimpleClaw prompts.")
    parser.add_argument(
        "--case",
        default="script/gepa/cases/novice_flow_v2.yaml",
        help="Path to the GEPA case yaml, relative to the SimpleClaw repo.",
    )
    parser.add_argument(
        "--reflection-provider",
        default=os.getenv("GEPA_REFLECTION_PROVIDER", "").strip(),
        choices=["", "kimi", "custom"],
        help="Optional provider preset. Use 'kimi' to auto-fill an OpenAI-compatible Kimi endpoint.",
    )
    parser.add_argument("--reflection-model", default=os.getenv("GEPA_REFLECTION_MODEL", "").strip())
    parser.add_argument(
        "--reflection-lm-kwargs-json",
        default=os.getenv("GEPA_REFLECTION_LM_KWARGS_JSON", "").strip(),
        help="JSON object forwarded to LiteLLM when reflection_model is a string.",
    )
    parser.add_argument("--module-selector", default="round_robin", choices=["all", "round_robin"])
    parser.add_argument("--reflection-minibatch-size", type=int, default=3)
    parser.add_argument("--max-metric-calls", type=int, default=80)
    parser.add_argument("--max-candidate-proposals", type=int, default=16)
    parser.add_argument("--target-score", type=float, default=None)
    parser.add_argument("--max-stale-iterations", type=int, default=0)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    case = load_case_file(args.case)
    train_examples = list(case.train_examples())
    val_examples = list(case.val_examples())
    holdout_examples = list(case.holdout_examples())
    if not train_examples:
        raise SystemExit("Case must include at least one example with split: dfeedback.")
    if not val_examples:
        raise SystemExit("Case must include at least one example with split: dpareto.")
    reflection_provider, reflection_model, reflection_kwargs = _resolve_reflection_lm(args)
    target_score = case.target_score if args.target_score is None else float(args.target_score)

    if args.dry_run:
        payload = {
            "case": case.to_dict(),
            "split_counts": {
                "dfeedback": len(train_examples),
                "dpareto": len(val_examples),
                "regression_or_test": len(holdout_examples),
            },
            "reflection_provider": reflection_provider,
            "reflection_model": reflection_model,
            "reflection_lm_kwargs": _redact_sensitive_mapping(reflection_kwargs),
            "module_selector": args.module_selector,
            "reflection_minibatch_size": args.reflection_minibatch_size,
            "max_metric_calls": args.max_metric_calls,
            "max_candidate_proposals": args.max_candidate_proposals,
            "target_score": target_score,
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return

    if not reflection_model:
        raise SystemExit(
            "Missing reflection model. Set --reflection-model, or configure "
            "GEPA_REFLECTION_PROVIDER=kimi with KIMI_API_KEY."
        )

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    run_dir = case.project_root / "script" / "gepa" / "runs" / f"{case.id}_{timestamp}"
    run_dir.mkdir(parents=True, exist_ok=True)

    seed_candidate = case.load_seed_candidate()
    _write_case_snapshot(run_dir, case, seed_candidate, reflection_provider, reflection_model, reflection_kwargs)

    evaluator = PromptOptimizationEvaluator(case, run_dir)
    prompt_paths = {spec.id: spec.path for spec in case.prompt_candidates}
    callbacks = [ProposalArtifactsCallback(run_dir, prompt_paths)]
    reflection_lm = _build_reflection_lm(reflection_provider, reflection_model, run_dir, reflection_kwargs)
    stop_callbacks: list[Any] = [ScoreThresholdStopper(target_score)]
    if args.max_stale_iterations > 0:
        stop_callbacks.append(NoImprovementStopper(args.max_stale_iterations))

    result = optimize_anything(
        seed_candidate=seed_candidate,
        evaluator=evaluator.evaluate,
        dataset=train_examples,
        valset=val_examples,
        objective=case.objective,
        background=case.background,
        config=GEPAConfig(
            engine=EngineConfig(
                run_dir=str(run_dir),
                max_metric_calls=args.max_metric_calls,
                max_candidate_proposals=args.max_candidate_proposals,
                parallel=False,
                cache_evaluation=False,
                display_progress_bar=False,
            ),
            reflection=ReflectionConfig(
                reflection_lm=reflection_lm,
                reflection_minibatch_size=args.reflection_minibatch_size,
                module_selector=args.module_selector,
            ),
            stop_callbacks=stop_callbacks,
            callbacks=callbacks,
        ),
    )

    best_candidate = dict(result.best_candidate)
    _write_candidate_tree(run_dir / "best_candidate", case, best_candidate)
    (run_dir / "result.json").write_text(
        json.dumps(result.to_dict(), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    summary = {
        "run_dir": str(run_dir),
        "best_idx": result.best_idx,
        "best_score": result.val_aggregate_scores[result.best_idx],
        "num_candidates": result.num_candidates,
        "total_metric_calls": result.total_metric_calls,
        "target_score": target_score,
        "split_counts": {
            "dfeedback": len(train_examples),
            "dpareto": len(val_examples),
            "regression_or_test": len(holdout_examples),
        },
    }
    (run_dir / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(json.dumps(summary, ensure_ascii=False))


def _write_case_snapshot(
    run_dir: Path,
    case,
    seed_candidate: dict[str, str],
    reflection_provider: str,
    reflection_model: str,
    reflection_kwargs: dict[str, Any],
) -> None:
    (run_dir / "case.json").write_text(
        json.dumps(case.to_dict(), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    (run_dir / "config.json").write_text(
        json.dumps(
            {
                "reflection_provider": reflection_provider,
                "reflection_model": reflection_model,
                "reflection_lm_kwargs": _redact_sensitive_mapping(reflection_kwargs),
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    _write_candidate_tree(run_dir / "seed_candidate", case, seed_candidate)


def _write_candidate_tree(base_dir: Path, case, candidate: dict[str, str]) -> None:
    for spec in case.prompt_candidates:
        content = candidate.get(spec.id)
        if content is None:
            continue
        target = base_dir / spec.path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(str(content), encoding="utf-8")


def _parse_json_dict(text: str) -> dict[str, Any]:
    if not text:
        return {}
    value = json.loads(text)
    if not isinstance(value, dict):
        raise SystemExit("reflection-lm-kwargs-json must be a JSON object")
    return value


def _resolve_reflection_lm(args: argparse.Namespace) -> tuple[str, str, dict[str, Any]]:
    reflection_kwargs = _parse_json_dict(args.reflection_lm_kwargs_json)
    provider = (args.reflection_provider or _default_provider()).strip().lower()

    if provider == "kimi":
        model_name = (args.reflection_model or os.getenv("KIMI_MODEL", "").strip() or "kimi-k2.5")
        api_key = os.getenv("KIMI_API_KEY", "").strip() or os.getenv("MOONSHOT_API_KEY", "").strip()
        if not api_key:
            raise SystemExit("Missing KIMI_API_KEY (or MOONSHOT_API_KEY) for GEPA reflection provider 'kimi'.")

        merged = {
            "api_base": os.getenv("KIMI_API_BASE", "").strip() or "https://api.moonshot.cn/v1",
            "api_key": api_key,
            **reflection_kwargs,
        }
        max_tokens = (
            os.getenv("GEPA_REFLECTION_MAX_TOKENS", "").strip()
            or os.getenv("KIMI_MAX_TOKENS", "").strip()
        )
        merged.setdefault("max_tokens", int(max_tokens) if max_tokens else 4096)
        timeout_s = (
            os.getenv("GEPA_REFLECTION_TIMEOUT_S", "").strip()
            or os.getenv("KIMI_TIMEOUT_S", "").strip()
        )
        if timeout_s and "timeout" not in merged:
            merged["timeout"] = float(timeout_s)
        thinking_type = (
            os.getenv("GEPA_KIMI_THINKING_TYPE", "").strip()
            or os.getenv("KIMI_THINKING_TYPE", "").strip()
        )
        merged.setdefault("thinking_type", thinking_type or "disabled")
        include_usage = _env_bool("GEPA_KIMI_INCLUDE_USAGE")
        if include_usage is None:
            include_usage = _env_bool("KIMI_INCLUDE_USAGE")
        if include_usage is not None:
            merged.setdefault("include_usage", include_usage)
        else:
            merged.setdefault("include_usage", True)
        return "kimi", model_name, merged

    model_name = args.reflection_model.strip()
    return "custom", model_name, reflection_kwargs


def _default_provider() -> str:
    if os.getenv("KIMI_API_KEY", "").strip() or os.getenv("MOONSHOT_API_KEY", "").strip():
        return "kimi"
    return "custom"


def _build_reflection_lm(provider: str, model: str, run_dir: Path, kwargs: dict[str, Any]):
    if provider == "kimi":
        return KimiStreamingReflectionLM(model=model, run_dir=run_dir, **kwargs)
    return LoggedReflectionLM(model, run_dir, **kwargs)


def _env_bool(name: str) -> bool | None:
    raw = os.getenv(name, "").strip().lower()
    if not raw:
        return None
    if raw in {"1", "true", "yes", "on"}:
        return True
    if raw in {"0", "false", "no", "off"}:
        return False
    raise SystemExit(f"Invalid boolean value for {name}: {raw!r}")


def _redact_sensitive_mapping(data: dict[str, Any]) -> dict[str, Any]:
    redacted: dict[str, Any] = {}
    for key, value in data.items():
        key_text = str(key).lower()
        if key_text in {"api_key", "access_token", "secret", "password", "token"}:
            redacted[key] = "***redacted***"
            continue
        redacted[key] = value
    return redacted


if __name__ == "__main__":
    main()
