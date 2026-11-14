"""Skill 基础数据结构与 SKILL.md Markdown 文件解析器。

==============================================================================
【模块核心架构与设计哲学】
==============================================================================
在 SimpleClaw Agent 体系中，技能(Skill)的设计理念遵循【文件即配置、文档即代码】:
1. 每一个技能以独立的 Markdown 文件(`SKILL.md`)存在于本地文件系统中。
2. 文件格式采用静态博客/现代文档通用的【YAML Frontmatter(头部元数据)+ Markdown Body(指南正文)】结构:
   - 头部(用 `---` 包裹):定义技能的轻量元信息(名称 name、一句话描述 description、触发时机 when_to_use、物化模式 materialization);
   - 正文:包含详细的操作步骤(SOP)、话术模板、心理安抚原则等供大模型遵循的完整指令。
3. 本模块定义了技能的核心数据契约(`SkillDescriptor`、`SkillDocument`)，并提供了容错性极强的解析器 `parse_skill_markdown`，
   支持多种字段别名、智能容错与自定义元数据保留。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import yaml


# 技能的两种物化注入模式(Materialization):
# - "observation": 单次观测模式(作为 ToolResult 结果供大模型当轮查看，不常驻 System Prompt)
# - "scene": 场景常驻模式(注入到 System Prompt 动态尾部，多轮交互中持续生效)
SkillMaterialization = Literal["observation", "scene"]


@dataclass(slots=True)
class SkillDescriptor:
    """已发现并加载的 Skill 轻量元数据描述符。

    【核心设计定位】:
    它是 `SKILL.md` 文件头部的结构化投射。体积极小，用于:
    1. 放入注册表清单，供调用方快速检查技能是否存在;
    2. 导出为轻量 YAML 索引，常驻在 System Prompt 的稳定前缀(Stable Prefix)中，
       让大模型以极低的 Token 成本(几十 Token)纵览所有可用能力。
    """

    # 技能唯一英文标识名(如 "objection_handling"、"skin_diary_guidance")
    name: str

    # 技能的一句话概要功能介绍(如 "处理用户对护肤品价格或繁琐步骤的疑虑")
    description: str

    # 极其明确的触发时机(如 "当用户表达嫌贵、担心刺激或怀疑效果时使用")，大模型靠此字段判断何时调起
    when_to_use: str

    # 该技能在磁盘上的物理文件绝对路径(Path 对象，方便调试和日志追踪)
    path: Path

    # 技能物化模式，默认为单次查阅的 "observation"，复杂多轮流程可声明为 "scene"
    materialization: SkillMaterialization = "observation"

    # 自定义扩展元数据字典
    # ========================================================================
    # 【为什么这里必须有一个 metadata 字段？】
    # 1. 【扩展性与透传槽(Extension Catch-All)】:
    #    业务方在编写 SKILL.md 的 YAML 头部时，常常会写很多业务自定义字段，
    #    比如:category="sales"、version="1.2.0"、tags=["high_priority"]、required_tools=["coupon_search"]。
    #    如果没有这个 metadata 字段，这些业务属性在解析时就会被白白丢弃！有了它，所有未显式声明的字段都能完整保留。
    # 2. 【Python 高频考点:为什么用 field(default_factory=dict)？】:
    #    在 Python 中，如果直接写 `metadata: dict = {}`，会导致所有 Skill 实例共享内存中同一个可变字典(Mutable Default 陷阱)！
    #    一旦一个技能改了 metadata，所有技能全被污染。使用 `default_factory=dict`，每个实例都会独立创建一个全新的空字典。
    # ========================================================================
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class SkillDocument:
    """已完成完整解析的技能实体文档对象。

    包含两部分:
    1. `descriptor`: 轻量元信息(上面定义的 SkillDescriptor)，放前缀使用;
    2. `body`: 剥离了 YAML 头部后的纯 Markdown 正文大文本，只有当技能激活时，
       才按需挂载到 System Prompt 动态尾部或作为 Tool 结果返回。
    """

    descriptor: SkillDescriptor
    body: str


def parse_skill_markdown(path: str | Path) -> SkillDocument:
    """【核心解析函数】:解析一个本地 `SKILL.md` 文件，拆分为元数据与正文。

    ==========================================================================
    【业务场景与智能容错】:
    实际工程中，不同开发者写的 `SKILL.md` 可能会有各种小瑕疵或写法习惯差异，比如:
    - 有人写 `name: ...`，有人写 `skill: ...`，有人甚至忘了写(此时以父文件夹名称保底);
    - 有人写 `when_to_use: ...`，有人简写成 `when: ...`;
    - 有人写 `materialization: scene`，有人写 `mode: overlay`。
    本解析器实现了全方位的向下兼容和自动标准化(Normalization)。

    Args:
        path (str | Path): 本地 `SKILL.md` 的文件路径。

    Returns:
        SkillDocument: 组装好的完整文档对象(包含描述符与正文)。

    【典型 SKILL.md 文件结构举例】:
    ```markdown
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
    ```
    """
    target = Path(path)
    # 读取原始文本并去除首尾多余空白
    raw = target.read_text(encoding="utf-8").strip()

    # 第一步:把 YAML Frontmatter 头部与 Markdown 正文切分开
    frontmatter, body = _split_frontmatter(raw)

    # 第二步:将 YAML 键名进行清洗和标准化
    data = _normalize_frontmatter(frontmatter)

    # 第三步:提取名称(优先级:data["name"] -> data["skill"] -> 上级目录文件夹名称)
    name = str(
        data.get("name")
        or data.get("skill")
        or target.parent.name
    ).strip()

    # 第四步:提取描述与触发时机
    description = str(data.get("description") or "").strip()
    when_to_use = str(data.get("when_to_use") or data.get("when") or "").strip()

    # 第五步:处理嵌套的 metadata 并标准化物化模式(支持 materialization / kind / mode 等别名)
    nested_metadata = data.get("metadata") if isinstance(data.get("metadata"), dict) else {}
    materialization = _normalize_materialization(
        data.get("materialization")
        or data.get("kind")
        or data.get("mode")
        or nested_metadata.get("simpleclaw_materialization")
    )

    # 第六步:打包为元数据描述符
    descriptor = SkillDescriptor(
        name=name,
        description=description,
        when_to_use=when_to_use,
        path=target,
        materialization=materialization,
        metadata=data,  # 完整保留原始 YAML 中的所有配置(如 category、author 等)
    )

    # 返回完整的解析结果
    return SkillDocument(descriptor=descriptor, body=body.strip())


def _split_frontmatter(raw: str) -> tuple[dict[str, Any], str]:
    """将包含 YAML Frontmatter 的 Markdown 原始文本切分为 (头部字典, 正文文本)。

    【切分逻辑】:
    1. 判断文本是否以 `---\n` 开头;如果不以其开头，说明该文件没有 YAML 头部，纯正文，直接返回 `({}, raw)`;
    2. 在第 4 个字符之后查找第二个 `\n---\n` 闭合标记;
    3. 取出闭合标记之间的文本，用 `yaml.safe_load()` 解析为字典;
    4. 闭合标记之后的全部内容，即为纯净的 Markdown 正文内容。
    5. 若 YAML 语法解析失败，做安全降级，不抛出崩溃，将原文作为纯正文返回。
    """
    if not raw.startswith("---\n"):
        return {}, raw

    # 寻找闭合的横线边界
    end = raw.find("\n---\n", 4)
    if end < 0:
        return {}, raw

    fm_text = raw[4:end].strip()
    # 截取闭合标记之后的所有文本作为正文
    body = raw[end + 5:]
    if not fm_text:
        return {}, body
    try:
        parsed = yaml.safe_load(fm_text)
    except Exception:
        # YAML 语法错误容错:不崩溃主进程，安全回退为纯正文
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
    一律统一标准化为标准字面量 `"scene"`(常驻到 System Prompt 动态尾部)。

    除上述之外的其他所有情况(或未声明)，一律保底收敛为默认的 `"observation"`(单次工具调用结果模式)。
    """
    value = str(raw or "").strip().lower()
    if value in {"scene", "scene_overlay", "overlay", "context", "contextual"}:
        return "scene"
    return "observation"
