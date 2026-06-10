"""七天皮肤序列生图：days.yaml 加载、prompt/请求体构造、VLM 验收判定（纯函数）。

与 Mojing / simpleclaw 解耦，仅供 gen_7day_faces.py / verify_7day_faces.py 使用。
"""

from __future__ import annotations

import base64
import json
from dataclasses import dataclass
from pathlib import Path

import yaml

SPEC_PATH = Path(__file__).parent / "days.yaml"
OUT_DIR = Path(__file__).parent / "out"

# 硬核对字段（不符必须重 roll）与软核对字段（不符仅告警）
HARD_FIELDS = ("severity", "pustule")
SOFT_FIELDS = ("sunburn", "forehead_comedones")


@dataclass(frozen=True)
class DaySpec:
    day: int
    date_label: str
    severity_label: str
    state: str
    skin_state: str   # 独立皮肤状态描述，用于无依赖并行生图；Day2-7 fallback 到 state
    refs: tuple[int, ...]
    expect: dict


@dataclass(frozen=True)
class Spec:
    image_model: str
    verify_model: str
    size: str
    persona: str      # 人物外貌描述（不含皮肤状态），用于并行生图
    base_prompt: str  # Day1 完整 prompt，供 CLI gen_7day_faces.py 使用
    edit_template: str
    days: tuple[DaySpec, ...]


def load_spec(path: Path = SPEC_PATH) -> Spec:
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    days = tuple(
        DaySpec(
            day=int(d["day"]),
            date_label=str(d["date_label"]),
            severity_label=str(d["severity_label"]),
            state=str(d.get("state", "")),
            skin_state=str(d.get("skin_state") or d.get("state") or ""),
            refs=tuple(int(r) for r in d.get("refs", [])),
            expect=dict(d["expect"]),
        )
        for d in raw["days"]
    )
    return Spec(
        image_model=str(raw["image_model"]),
        verify_model=str(raw["verify_model"]),
        size=str(raw["size"]),
        persona=str(raw.get("persona", "")),
        base_prompt=str(raw["base_prompt"]),
        edit_template=str(raw["edit_template"]),
        days=days,
    )


def build_prompt(spec: Spec, day: DaySpec) -> str:
    if not day.state:
        return spec.base_prompt
    return spec.edit_template.format(state=day.state)


def build_generation_body(spec: Spec, day: DaySpec, ref_data_urls: list[str]) -> dict:
    body: dict = {
        "model": spec.image_model,
        "prompt": build_prompt(spec, day),
        "size": spec.size,
        "response_format": "b64_json",
        "watermark": False,
    }
    if ref_data_urls:
        body["image"] = list(ref_data_urls)
    return body


def to_data_url(png_path: Path) -> str:
    encoded = base64.b64encode(png_path.read_bytes()).decode("ascii")
    return f"data:image/png;base64,{encoded}"


def parse_verdict(raw_text: str) -> dict:
    """剥掉可能的 ```json 围栏后解析 VLM 输出。"""
    text = raw_text.strip()
    if text.startswith("```"):
        lines = [ln for ln in text.splitlines() if not ln.strip().startswith("```")]
        text = "\n".join(lines)
    return json.loads(text)


def judge_verdict(day: DaySpec, verdict: dict) -> tuple[list[str], list[str]]:
    """返回 (硬核对失败列表, 软核对告警列表)，元素为可读消息。"""
    hard_fails: list[str] = []
    soft_warns: list[str] = []
    for field in HARD_FIELDS:
        allowed = day.expect.get(field)
        if allowed is not None and verdict.get(field) not in allowed:
            hard_fails.append(
                f"day{day.day} {field}: got={verdict.get(field)!r} expect={allowed!r}"
            )
    for field in SOFT_FIELDS:
        allowed = day.expect.get(field)
        if allowed is not None and verdict.get(field) not in allowed:
            soft_warns.append(
                f"day{day.day} {field}: got={verdict.get(field)!r} expect={allowed!r}"
            )
    return hard_fails, soft_warns
