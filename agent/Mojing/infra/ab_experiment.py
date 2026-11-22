"""基于 SHA-256 确定性分桶哈希的在线 A/B 实验引擎。"""

from __future__ import annotations

import hashlib
import os
from collections.abc import Mapping
from dataclasses import dataclass


@dataclass(frozen=True)
class ExperimentConfig:
    """单组在线 A/B 实验配置定义（实验名、流量占比与策略变体）。"""

    name: str
    enabled: bool
    treatment_ratio: float
    default_variant: str = "treatment"
    description: str = ""


def assign_variant(
    experiment_name: str,
    subject_key: str,
    *,
    treatment_ratio: float = 0.5,
    override: str | None = None,
) -> str:
    """通过 SHA-256 哈希将同一实验主体稳定确定性地分配到 ``control``（对照组）或 ``treatment``（实验组）。"""
    if override in ("control", "treatment"):
        return override
    ratio = max(0.0, min(1.0, float(treatment_ratio)))
    if ratio <= 0.0:
        return "control"
    if ratio >= 1.0:
        return "treatment"
    digest = hashlib.sha256(f"{experiment_name}:{subject_key}".encode()).digest()
    bucket = int.from_bytes(digest[:8], "big") / float(1 << 64)
    return "treatment" if bucket < ratio else "control"


def _float_env(name: str, default: float) -> float:
    raw = (os.getenv(name) or "").strip()
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def load_experiments() -> tuple[ExperimentConfig, ...]:
    """从环境变量中加载当前生效的在线 A/B 实验配置集合。"""
    rag_enabled = os.getenv("MOJING_RAG_ENABLED", "1").strip() == "1"
    ab_ratio = _float_env("MOJING_AB_RAG_RATIO", 1.0 if rag_enabled else 0.0)
    ab_active = os.getenv("MOJING_AB_RAG_ENABLED", "0").strip() == "1"
    experiments: list[ExperimentConfig] = [
        ExperimentConfig(
            name="skinvault_rag_v1",
            enabled=ab_active,
            treatment_ratio=ab_ratio,
            default_variant="treatment" if rag_enabled else "control",
            description="Online A/B split for search_skincare_knowledge (SkinVault RAG)",
        ),
    ]
    if os.getenv("MOJING_AB_PROMPT_ENABLED", "0").strip() == "1":
        experiments.append(
            ExperimentConfig(
                name="prompt_advisor_ab",
                enabled=True,
                treatment_ratio=_float_env("MOJING_AB_PROMPT_RATIO", 0.5),
                default_variant="treatment",
                description="Online A/B split for mojing.main_advisor prompt versions (control=ab-control vs treatment=production)",
            )
        )
    return tuple(experiments)


def resolve_prompt_label(ab_variants: Mapping[str, str]) -> str:
    """根据 ``prompt_advisor_ab`` 分桶结果映射到 Langfuse Prompt 部署标签。"""
    if ab_variants.get("prompt_advisor_ab") == "control":
        return "ab-control"
    return "production"


_CORRECTION_SIGNALS: tuple[str, ...] = (
    "不对",
    "答错了",
    "搞错了",
    "说错了",
    "不是这个意思",
    "你理解错了",
    "没听懂",
    "胡说",
    "别编",
    "重说",
    "重新回答",
    "不是这款",
)


def is_user_correction_message(text: str) -> bool:
    """检测用户下一轮回复中的显式纠错或不满信号，作为线上实验的防劣化安全护栏指标。"""
    clean = str(text or "").strip().lower()
    if not clean or len(clean) > 80:
        return False
    return any(sig in clean for sig in _CORRECTION_SIGNALS)


def evaluate_experiments(
    *,
    tenant_key: str,
    overrides: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """为指定租户/主体计算其命中的全部活跃 A/B 实验分组结果。"""
    assignments: dict[str, str] = {}
    override_map = dict(overrides or {})
    for exp in load_experiments():
        forced = override_map.get(exp.name)
        if forced in ("control", "treatment"):
            assignments[exp.name] = forced
        elif exp.enabled:
            assignments[exp.name] = assign_variant(
                exp.name,
                tenant_key or "anonymous",
                treatment_ratio=exp.treatment_ratio,
            )
        else:
            assignments[exp.name] = exp.default_variant
    return assignments
