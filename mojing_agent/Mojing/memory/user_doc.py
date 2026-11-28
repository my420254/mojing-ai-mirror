"""Deterministic L1 USER.md section helpers (zero-LLM, prefix-cache safe)."""

from __future__ import annotations

import re
from pathlib import Path

_MOJING_ROOT = Path(__file__).parents[1]
_USER_MD_TEMPLATE_PATH = _MOJING_ROOT / "workspace" / "USER.md.skeleton"

USER_SECTION_KEYS = ("identity", "style", "skin", "lifestyle", "goals")
_MANAGED_USER_SECTIONS = ("## Learned Skin Profile",)
_LEARNED_PROFILE_LABELS = (
    "肤龄阶段",
    "肤色调",
    "主要肤况",
    "问题分布",
    "皮肤总评",
    "皮肤优势",
    "护理关注点",
    "最近图片建档时间",
)

_RAW_GPS_COORDINATE_RE = re.compile(
    r"(?<!\d)-?\d{1,2}\.\d{3,}\s*,\s*-?\d{1,3}\.\d{3,}(?!\d)"
)


def load_user_md_template() -> str:
    if _USER_MD_TEMPLATE_PATH.exists():
        return _USER_MD_TEMPLATE_PATH.read_text(encoding="utf-8").strip()
    return ""


def contains_markdown_heading(content: str) -> bool:
    return re.search(r"(?m)^#{1,2}\s+", content) is not None


def contains_raw_gps_coordinates(content: str) -> bool:
    return bool(_RAW_GPS_COORDINATE_RE.search(str(content or "")))


def _learned_profile_label(line: str) -> str | None:
    stripped = line.strip()
    if stripped.startswith("- "):
        stripped = stripped[2:].strip()
    for label in _LEARNED_PROFILE_LABELS:
        if stripped.startswith(f"{label}：") or stripped.startswith(f"{label}:"):
            return label
    return None


def contains_managed_profile_content(content: str) -> bool:
    if "Learned Skin Profile" in content:
        return True
    label_count = 0
    has_anchor = False
    for line in content.splitlines():
        label = _learned_profile_label(line)
        if label is None:
            continue
        label_count += 1
        if label in {"肤龄阶段", "问题分布", "皮肤总评", "最近图片建档时间"}:
            has_anchor = True
    return has_anchor and label_count >= 3


def _section_match(content: str, heading: str) -> re.Match[str] | None:
    heading_esc = re.escape(heading)
    pattern = rf"(?im)^{heading_esc}[^\n]*(?:\n(?!##\s+).*)*"
    return re.search(pattern, content)


def _replace_section(content: str, heading: str, replacement: str) -> str:
    heading_esc = re.escape(heading)
    pattern = rf"(?im)^{heading_esc}[^\n]*(?:\n(?!##\s+).*)*"
    return re.sub(pattern, replacement.strip(), content.strip(), count=1).strip()


def _first_managed_section_start(content: str) -> int | None:
    starts = []
    for heading in _MANAGED_USER_SECTIONS:
        match = _section_match(content, heading)
        if match:
            starts.append(match.start())
    return min(starts) if starts else None


def _replace_or_append_section(content: str, heading: str, replacement: str) -> str:
    if _section_match(content, heading):
        return _replace_section(content, heading, replacement)

    insertion_at = _first_managed_section_start(content)
    if insertion_at is None:
        return f"{content.strip()}\n\n{replacement.strip()}".strip()

    before = content[:insertion_at].rstrip()
    after = content[insertion_at:].lstrip()
    return f"{before}\n\n{replacement.strip()}\n\n{after}".strip()


def _default_user_md() -> str:
    sections = [f"## {section}\n\n（无内容）" for section in USER_SECTION_KEYS]
    sections.extend(_MANAGED_USER_SECTIONS)
    return "\n\n".join(sections).strip()


def _normalize_section_body(body: str) -> str:
    return body.strip() or "（无内容）"


def update_user_section(existing: str, section: str, body: str) -> str:
    if section not in USER_SECTION_KEYS:
        raise ValueError(f"unknown USER.md section: {section}")
    if contains_markdown_heading(body):
        raise ValueError("USER.md section content must not include #/## headings")
    if contains_managed_profile_content(body):
        raise ValueError("USER.md section content must not include Learned Skin Profile fields")
    if contains_raw_gps_coordinates(body):
        raise ValueError("USER.md must not store raw GPS coordinates")
    content = existing.strip() or load_user_md_template() or _default_user_md()
    replacement = f"## {section}\n\n{_normalize_section_body(body)}"
    return _replace_or_append_section(content, f"## {section}", replacement)


def _normalize_bullet(text: str) -> str:
    line = " ".join(str(text or "").strip().splitlines()).strip()
    if line.startswith("- "):
        line = line[2:].strip()
    return line


def upsert_user_section_bullet(
    existing: str,
    section: str,
    bullet: str,
    *,
    remove_substrings: tuple[str, ...] = (),
) -> str:
    if section not in USER_SECTION_KEYS:
        raise ValueError(f"unknown USER.md section: {section}")
    clean_bullet = _normalize_bullet(bullet)
    if not clean_bullet:
        return existing.strip()
    if contains_markdown_heading(clean_bullet):
        raise ValueError("USER.md bullet must not include #/## headings")
    if contains_managed_profile_content(clean_bullet):
        raise ValueError("USER.md bullet must not include Learned Skin Profile fields")
    if contains_raw_gps_coordinates(clean_bullet):
        raise ValueError("USER.md must not store raw GPS coordinates")

    base = existing.strip() or load_user_md_template() or _default_user_md()
    match = _section_match(base, f"## {section}")
    current_lines: list[str] = []
    if match:
        raw_block = match.group(0).splitlines()[1:]
        for line in raw_block:
            stripped = line.strip()
            if not stripped or stripped == "（无内容）":
                continue
            if remove_substrings and any(s and s in stripped for s in remove_substrings):
                continue
            if _normalize_bullet(stripped) == clean_bullet:
                continue
            current_lines.append(line.rstrip())
    current_lines.append(f"- {clean_bullet}")
    return update_user_section(base, section, "\n".join(current_lines))
