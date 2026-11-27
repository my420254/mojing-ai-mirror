"""Skill 基础数据结构与 SKILL.md Markdown 文件解析器。

==============================================================================
【模块核心架构与设计哲学】
==============================================================================
在 SimpleClaw Agent 体系中，技能(Skill)的设计理念遵循【文件即配置、文档即代码】:
1. 每一个技能以独立的 Markdown 文件('SKILL.md')存在于本地文件系统中。
2. 文件格式采用静态博客/现代文档通用的【YAML Frontmatter(头部元数据)+ Markdown Body(指南正文)】结构:
   - 头部(用 '---' 包裹):定义技能的轻量元信息(名称 name、一句话描述 description、触发时机 when_to_use、物化模式 materialization);
   - 正文:包含详细的操作步骤(SOP)、话术模板、心理安抚原则等供大模型遵循的完整指令。
3. 本模块定义了技能的核心数据契约('SkillDescriptor'、'SkillDocument')，并提供了容错性极强的解析器 'parse_skill_markdown'，
   支持多种字段别名、智能容错与自定义元数据保留。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import yaml


SkillMaterialization = Literal["observation", "scene"]


@dataclass(slots=True)
class SkillDescriptor:
    """已发现并加载的 Skill 轻量元数据描述符。

    【核心设计定位】:
    它是 'SKILL.md' 文件头部的结构化投射。体积极小，用于:
    1. 放入注册表清单，供调用方快速检查技能是否存在;
    2. 导出为轻量 YAML 索引，常驻在 System Prompt 的稳定前缀(Stable Prefix)中，
       让大模型以极低的 Token 成本(几十 Token)纵览所有可用能力。
    """

    name: str

    description: str

    when_to_use: str

    path: Path

    materialization: SkillMaterialization = "observation"

    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class SkillDocument:
    """已完成完整解析的技能实体文档对象。

    包含两部分:
    1. 'descriptor': 轻量元信息(上面定义的 SkillDescriptor)，放前缀使用;
    2. 'body': 剥离了 YAML 头部后的纯 Markdown 正文大文本，只有当技能激活时，
       才按需挂载到 System Prompt 动态尾部或作为 Tool 结果返回。
    """

    descriptor: SkillDescriptor
    body: str


def parse_skill_markdown(path: str | Path) -> SkillDocument:
    """【核心解析函数】:解析一个本地 'SKILL.md' 文件，拆分为元数据与正文。

    ==========================================================================
    【业务场景与智能容错】:
    实际工程中，不同开发者写的 'SKILL.md' 可能会有各种小瑕疵或写法习惯差异，比如:
    - 有人写 'name: ...'，有人写 'skill: ...'，有人甚至忘了写(此时以父文件夹名称保底);
    - 有人写 'when_to_use: ...'，有人简写成 'when: ...';
    - 有人写 'materialization: scene'，有人写 'mode: overlay'。
    本解析器实现了全方位的向下兼容和自动标准化(Normalization)。

    Args:
        path (str | Path): 本地 'SKILL.md' 的文件路径。

    Returns:
        SkillDocument: 组装好的完整文档对象(包含描述符与正文)。

    【典型 SKILL.md 文件结构举例】:
    '''markdown
    ---
    name: objection_handling
    description: 价格异议处理
    when_to_use: 用户嫌护肤品太贵时使用
    materialization: scene
    category: negotiation
    ---
    ## 异议处理核心 SOP:
    1. 倾听共情用户预算;
    2. 拆解每日使用单价;
    3. 强调成分修复价值。
    '''
    """
    target = Path(path)
    raw = target.read_text(encoding="utf-8").strip()

    frontmatter, body = _split_frontmatter(raw)

    data = _normalize_frontmatter(frontmatter)

    name = str(
        data.get("name")
        or data.get("skill")
        or target.parent.name
    ).strip()

    description = str(data.get("description") or "").strip()
    when_to_use = str(data.get("when_to_use") or data.get("when") or "").strip()

    nested_metadata = data.get("metadata") if isinstance(data.get("metadata"), dict) else {}
    materialization = _normalize_materialization(
        data.get("materialization")
        or data.get("kind")
        or data.get("mode")
        or nested_metadata.get("simpleclaw_materialization")
    )

    descriptor = SkillDescriptor(
        name=name,
        description=description,
        when_to_use=when_to_use,
        path=target,
        materialization=materialization,
        metadata=data,
    )

    return SkillDocument(descriptor=descriptor, body=body.strip())


def _split_frontmatter(raw: str) -> tuple[dict[str, Any], str]:
    """将包含 YAML Frontmatter 的 Markdown 原始文本切分为 (头部字典, 正文文本)。

    【切分逻辑】:
    1. 判断文本是否以 '---\n' 开头;如果不以其开头，说明该文件没有 YAML 头部，纯正文，直接返回 '({}, raw)';
    2. 在第 4 个字符之后查找第二个 '\n---\n' 闭合标记;
    3. 取出闭合标记之间的文本，用 'yaml.safe_load()' 解析为字典;
    4. 闭合标记之后的全部内容，即为纯净的 Markdown 正文内容。
    5. 若 YAML 语法解析失败，做安全降级，不抛出崩溃，将原文作为纯正文返回。
    """
    if not raw.startswith("---\n"):
        return {}, raw

    end = raw.find("\n---\n", 4)
    if end < 0:
        return {}, raw

    fm_text = raw[4:end].strip()
    body = raw[end + 5:]
    if not fm_text:
        return {}, body
    try:
        parsed = yaml.safe_load(fm_text)
    except Exception:
        return {}, raw
    if not isinstance(parsed, dict):
        return {}, body
    return parsed, body


def _normalize_frontmatter(data: dict[str, Any]) -> dict[str, Any]:
    """清洗 YAML 头部字典，去除键名两端的空白字符，保证键名的纯净。"""
    result: dict[str, Any] = {}
    for key, value in (data or {}).items():
        if not isinstance(key, str):
            continue
        result[key.strip()] = value
    return result


def _normalize_materialization(raw: Any) -> SkillMaterialization:
    """【物化模式标准化映射】:将开发者各种五花八门的别名统一收敛为标准枚举。

    【别名兼容规则】:
    如果开发者在 YAML 中写了以下任何一个词:
    - "scene"(场景)
    - "scene_overlay"(场景覆盖)
    - "overlay"(覆盖层)
    - "context"(上下文)
    - "contextual"(上下文相关)
    一律统一标准化为标准字面量 '"scene"'(常驻到 System Prompt 动态尾部)。

    除上述之外的其他所有情况(或未声明)，一律保底收敛为默认的 '"observation"'(单次工具调用结果模式)。
    """
    value = str(raw or "").strip().lower()
    if value in {"scene", "scene_overlay", "overlay", "context", "contextual"}:
        return "scene"
    return "observation"
