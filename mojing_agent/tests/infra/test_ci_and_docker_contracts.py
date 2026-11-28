"""Red-Green-Refactor contract tests for ADR-0010 Ticket 04: Dockerfiles, entrypoint & Monorepo CI."""

from __future__ import annotations

from pathlib import Path

import yaml

MONOREPO_ROOT = Path(__file__).resolve().parents[3]
AGENT_ROOT = MONOREPO_ROOT / "mojing_agent"
BACKEND_ROOT = MONOREPO_ROOT / "mojing-backend"
MINI_ROOT = MONOREPO_ROOT / "MagicMirrorFrontEndV2"


def test_agent_dockerfile_and_entrypoint_are_stateless_and_valid() -> None:
    df = (AGENT_ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "simpleclaw" not in df
    assert "COPY admin" not in df
    assert "redis-server" not in df
    assert "USER appuser" in df
    assert "/healthz" in df

    for line in df.splitlines():
        stripped = line.strip()
        if stripped.startswith("COPY ") and "--from=" not in stripped:
            parts = stripped.split()
            if len(parts) >= 3:
                src = parts[1].rstrip("/")
                assert (AGENT_ROOT / src).exists(), f"Missing Dockerfile COPY source: {src}"

    ep = (AGENT_ROOT / "entrypoint.sh").read_text(encoding="utf-8")
    assert "redis-server --daemonize" not in ep
    assert "--timeout-graceful-shutdown" in ep


def test_backend_dockerfile_multistage_exists() -> None:
    df_path = BACKEND_ROOT / "Dockerfile"
    assert df_path.exists(), "mojing-backend/Dockerfile must exist"
    df = df_path.read_text(encoding="utf-8")
    assert "./cmd/mojing-server" in df
    assert "./cmd/mojing-worker" in df
    assert "USER appuser" in df


def test_monorepo_github_actions_workflows_parse_and_enforce_gates() -> None:
    ci_path = MONOREPO_ROOT / ".github" / "workflows" / "ci.yml"
    eval_path = MONOREPO_ROOT / ".github" / "workflows" / "eval-gate.yml"
    assert ci_path.exists(), ".github/workflows/ci.yml must exist"
    assert eval_path.exists(), ".github/workflows/eval-gate.yml must exist"

    ci_doc = yaml.safe_load(ci_path.read_text(encoding="utf-8"))
    ci_text = ci_path.read_text(encoding="utf-8")
    assert isinstance(ci_doc, dict) and "jobs" in ci_doc
    for job in ("agent-ci", "backend-ci", "miniprogram-ci"):
        assert job in ci_doc["jobs"]

    assert "eval/golden/" in ci_text
    assert "verify_regression_append_only" in ci_text
    assert "run_arch_watchdog.sh" in ci_text
    assert "pytest tests/" in ci_text
    assert "go vet" in ci_text
    assert "go test -race" in ci_text
    assert "docker build" in ci_text
    assert "npm run typecheck" in ci_text
    assert "npm run test:realtime" in ci_text
    assert "npm run build" in ci_text

    eval_doc = yaml.safe_load(eval_path.read_text(encoding="utf-8"))
    eval_text = eval_path.read_text(encoding="utf-8")
    assert isinstance(eval_doc, dict) and "jobs" in eval_doc
    assert "run_convergence_eval.py" in eval_text
    assert "calibrate_judge.py" in eval_text
    assert "release_gate.py" in eval_text


def test_miniprogram_upload_ci_script_present() -> None:
    pkg = (MINI_ROOT / "package.json").read_text(encoding="utf-8")
    assert '"upload:ci"' in pkg
    assert (MINI_ROOT / "scripts" / "upload-ci.cjs").exists()
