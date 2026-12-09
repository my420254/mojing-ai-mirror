from __future__ import annotations

import hashlib
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass


@dataclass(frozen=True)
class ExperimentConfig:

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
    clean = str(text or "").strip().lower()
    if not clean or len(clean) > 80:
        return False
    return any(sig in clean for sig in _CORRECTION_SIGNALS)


_ACK_OR_SHORT_PHRASES: frozenset[str] = frozenset(
    {
        "好的",
        "好滴",
        "收到",
        "谢谢",
        "谢谢你",
        "知道了",
        "明白",
        "继续",
        "嗯嗯",
        "哦哦",
        "可以",
        "行吧",
        "算了",
    }
)
_REFORM_STRIP_RE = re.compile(r"[\s，。！？、；：“”‘’（）().,!?;:\"'`~～]+")
_CITY_OR_NUM_RE = re.compile(
    r"(?:北京|上海|广州|深圳|杭州|成都|武汉|南京|西安|重庆|天津|苏州|长沙|郑州|青岛|宁波|厦门|福州|济南|长春|太原|合肥|南昌|昆明|贵阳|南宁|海口|三亚|兰州|银川|西宁|拉萨|无锡|佛山|东莞|珠海|桂林|香港|澳门|台北|\d+)"
)


def is_query_reformulation(
    prev_query: str,
    curr_query: str,
    *,
    threshold: float = 0.55,
) -> bool:
    """Detect whether curr_query is a frustrated/ununderstood reformulation of prev_query in O(1) memory."""
    clean_prev = _REFORM_STRIP_RE.sub("", str(prev_query or "").strip().lower())
    clean_curr = _REFORM_STRIP_RE.sub("", str(curr_query or "").strip().lower())
    if len(clean_prev) < 4 or len(clean_curr) < 4:
        return False
    if clean_prev in _ACK_OR_SHORT_PHRASES or clean_curr in _ACK_OR_SHORT_PHRASES:
        return False
    if clean_prev == clean_curr:
        return True

    prev_entities = set(_CITY_OR_NUM_RE.findall(clean_prev))
    curr_entities = set(_CITY_OR_NUM_RE.findall(clean_curr))
    if prev_entities and curr_entities and prev_entities != curr_entities:
        return False

    from Mojing.rag.zh_tokenizer import tokenize_rag_terms

    t_prev = set(tokenize_rag_terms(clean_prev))
    t_curr = set(tokenize_rag_terms(clean_curr))
    tok_dice = (2.0 * len(t_prev & t_curr) / (len(t_prev) + len(t_curr))) if (t_prev and t_curr) else 0.0

    bg_prev = {clean_prev[i : i + 2] for i in range(len(clean_prev) - 1)}
    bg_curr = {clean_curr[i : i + 2] for i in range(len(clean_curr) - 1)}
    bg_dice = (2.0 * len(bg_prev & bg_curr) / (len(bg_prev) + len(bg_curr))) if (bg_prev and bg_curr) else 0.0

    score = 0.5 * tok_dice + 0.5 * bg_dice
    return score >= threshold


def evaluate_experiments(
    *,
    tenant_key: str,
    overrides: Mapping[str, str] | None = None,
) -> dict[str, str]:
    return _assign_experiments(
        load_experiments(), tenant_key=tenant_key, overrides=overrides
    )


def _assign_experiments(
    experiments: tuple[ExperimentConfig, ...],
    *,
    tenant_key: str,
    overrides: Mapping[str, str] | None = None,
) -> dict[str, str]:
    assignments: dict[str, str] = {}
    override_map = dict(overrides or {})
    for exp in experiments:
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


_AB_OVERRIDES_CACHE_TTL_S = 5.0
_ab_overrides_cache: tuple[float, dict[str, str]] | None = None


def clear_ab_override_cache_for_tests() -> None:
    global _ab_overrides_cache
    _ab_overrides_cache = None


async def _fetch_redis_ab_overrides(redis_client: Any) -> dict[str, str]:
    global _ab_overrides_cache
    import time
    from loguru import logger

    if redis_client is None:
        return {}
    now = time.monotonic()
    if _ab_overrides_cache is not None and (now - _ab_overrides_cache[0]) < _AB_OVERRIDES_CACHE_TTL_S:
        return _ab_overrides_cache[1]
    try:
        raw = await redis_client.hgetall("mojing:ab:overrides")
        parsed: dict[str, str] = {}
        for k, v in (raw or {}).items():
            ks = k.decode("utf-8") if isinstance(k, (bytes, bytearray)) else str(k)
            vs = v.decode("utf-8") if isinstance(v, (bytes, bytearray)) else str(v)
            parsed[ks] = vs
        _ab_overrides_cache = (now, parsed)
        return parsed
    except Exception as exc:
        logger.warning("Failed to read Redis A/B overrides, using env defaults: {}", exc)
        return {}


async def load_experiments_dynamic(
    redis_client: Any = None,
) -> tuple[ExperimentConfig, ...]:
    """Load experiments with live Redis Hash overrides (zero-restart rollback)."""
    redis_overrides = await _fetch_redis_ab_overrides(redis_client)
    base_list = list(load_experiments())
    names = {exp.name for exp in base_list}
    if "prompt_advisor_ab" not in names and redis_overrides.get("prompt_advisor_ab:enabled") == "1":
        base_list.append(
            ExperimentConfig(
                name="prompt_advisor_ab",
                enabled=True,
                treatment_ratio=_float_env("MOJING_AB_PROMPT_RATIO", 0.5),
                default_variant="treatment",
                description="Online A/B split for mojing.main_advisor prompt versions",
            )
        )

    out: list[ExperimentConfig] = []
    for exp in base_list:
        en_raw = redis_overrides.get(f"{exp.name}:enabled")
        ratio_raw = redis_overrides.get(f"{exp.name}:ratio")
        enabled = exp.enabled if en_raw is None else (en_raw.strip() == "1")
        ratio = exp.treatment_ratio
        if ratio_raw is not None:
            try:
                ratio = max(0.0, min(1.0, float(ratio_raw)))
            except ValueError as exc:
                logger.warning("invalid dynamic A/B ratio override for {}: {!r} ({})", exp.name, ratio_raw, exc)
        out.append(
            ExperimentConfig(
                name=exp.name,
                enabled=enabled,
                treatment_ratio=ratio,
                default_variant=exp.default_variant,
                description=exp.description,
            )
        )
    return tuple(out)


async def evaluate_experiments_async(
    *,
    tenant_key: str,
    redis_client: Any = None,
    overrides: Mapping[str, str] | None = None,
) -> dict[str, str]:
    experiments = await load_experiments_dynamic(redis_client)
    return _assign_experiments(
        experiments, tenant_key=tenant_key, overrides=overrides
    )
