"""SkillRegistry — 管理本地 SKILL.md 的发现、索引与正文按需加载。

==============================================================================
【模块核心架构与设计哲学】
==============================================================================
在传统的 Agent 设计中,开发者通常把所有的操作手册、业务规范直接硬编码塞进系统提示词中。
当业务扩展出几十个复杂技能(例如“异议处理”、“敏感肌护理指导”、“护肤柜整理”、“价格谈判”)时,
全量塞入会导致三大致命问题:
1. 【Token 爆炸】:每个技能几百上千字,全塞进去导致 Prompt 动辄上万 Token,成本高昂。
2. 【大模型注意力分散(Lost in the Middle)】:技能太多、规则冲突,模型往往顾此失彼。
3. 【前缀缓存频繁失效】:一旦某个技能微调,所有请求的 Prompt Cache 全部报废。

为了解决这一问题,SimpleClaw 采用了【渐进式暴露(Progressive Disclosure)】思想:
1. 【本地文件即技能】:每个技能定义为一个单独的文件夹,内部包含一个 `SKILL.md`。
   - 文件头部为 YAML Frontmatter(包含 name、description、when_to_use 等元数据)。
   - 文件下半部分为具体的详细操作指南(Markdown 正文)。
2. 【目录进前缀,正文进尾部】:
   - `render_index()`:只生成极薄的 YAML 技能目录(几十 Token),常驻在 System Prompt 的稳定前缀中。
     大模型随时能看到“有哪些技能可用”,且不会破坏 Prompt Cache。
   - `render_skill_body(name)`:只有当前场景明确激活该技能时,才把详细操作手册按需加载并挂载到动态尾部。
3. 【物化模式区分】:
   - `scene`(场景常驻技能):一旦激活,在当前场景的多轮交互中持续生效。
   - `observation`(单次观测技能):仅本轮临时使用,用完即焚。
"""

from __future__ import annotations

from pathlib import Path
from typing import Iterable

import yaml

from Mojing.skills.base import SkillDescriptor, SkillDocument, parse_skill_markdown


class SkillRegistry:
    """本地技能注册表:负责扫描、加载、缓存与渲染本地所有的 `SKILL.md` 文档。

    核心职责:
    1. 自动发现:递归扫描指定目录下的所有 `SKILL.md` 文件并解析。
    2. 目录生成:导出轻量级的 YAML 索引(供稳定前缀使用)。
    3. 正文物化:根据技能名称提取完整的 Markdown 指南(供动态尾部使用)。
    """

    def __init__(self, roots: Iterable[str | Path] | None = None) -> None:
        """初始化技能注册表。

        【参数详解与意义】:
        Args:
            roots (Iterable[str | Path] | None):
                【类型】目录路径的可迭代集合(如列表或集合)。
                【用法】例如传入 `["/app/mojing/skills", "./custom_skills"]`。
                【意义与好处】指定技能文件的扫描根目录。若传入了根目录,初始化时会自动触发 `discover()`,
                实现零配置的自动发现与注册。
        """
        self._roots = [Path(root) for root in (roots or [])]
        # 内存中缓存的技能文档字典:{skill_name: SkillDocument}
        self._documents: dict[str, SkillDocument] = {}
        # 如果指定了扫描路径,立即执行全量发现
        if self._roots:
            self.discover()

    @property
    def roots(self) -> list[Path]:
        """获取当前注册表配置的所有扫描根目录路径列表。"""
        return list(self._roots)

    @property
    def skill_names(self) -> list[str]:
        """获取当前已注册的所有技能名称列表(按字母升序排序)。

        【示例】:
            `['objection_handling', 'skin_diary_guidance', 'skincare_cabinet_sort']`
        """
        return sorted(self._documents)

    def descriptors(self) -> list[SkillDescriptor]:
        """获取所有已注册技能的元数据描述符(SkillDescriptor)列表。

        每个描述符仅包含:
        - `name`: 技能唯一名称
        - `description`: 一句话功能描述
        - `when_to_use`: 明确的触发时机与场景
        - `materialization`: 物化模式("scene" 或 "observation")
        不包含正文大文本,非常轻量。
        """
        return [self._documents[name].descriptor for name in self.skill_names]

    def discover(self) -> None:
        """递归扫描所有根目录,发现并注册所有符合规范的 `SKILL.md` 文件。

        【执行机制】:
        遍历 `self._roots` 中的每一个目录路径:
        1. 检查目录是否存在;
        2. 使用 `root.rglob("SKILL.md")` 进行深层子目录遍历;
        3. 调用 `parse_skill_markdown(path)` 解析文件的 YAML 头与 Markdown 体;
        4. 调用 `register_document()` 存入内存字典。
        """
        for root in self._roots:
            if not root.exists():
                continue
            for path in root.rglob("SKILL.md"):
                self.register_document(parse_skill_markdown(path))

    def register_document(self, document: SkillDocument) -> None:
        """手动或自动注册一个已解析的技能文档对象(SkillDocument)。

        【参数】:
            document (SkillDocument): 包含元数据 descriptor 和正文 body 的完整文档对象。

        【异常】:
            ValueError: 如果技能文档没有指定有效的 `name` 字段,抛出异常阻断,防止注册匿名技能。
        """
        name = document.descriptor.name.strip()
        if not name:
            raise ValueError(f"Invalid skill name from {document.descriptor.path}")
        self._documents[name] = document

    def get(self, name: str) -> SkillDescriptor | None:
        """根据技能名称查询其轻量元数据描述符(SkillDescriptor)。

        【用法】:
            主要用于快速判断技能是否存在,或者查看其 `when_to_use` 使用时机,
            若不存在安全返回 None,不会抛出异常。
        """
        document = self._documents.get(str(name or "").strip())
        return document.descriptor if document is not None else None

    def load(self, name: str) -> SkillDocument | None:
        """根据技能名称加载完整的技能文档对象(包含元数据与正文)。

        【用法】:
            若技能不存在返回 None。适用于调用方自行做存在性检查的场景。
        """
        return self._documents.get(str(name or "").strip())

    def require(self, name: str) -> SkillDocument:
        """强一致性加载指定技能文档,若不存在则抛出友好的 KeyError。

        【异常提示亮点】:
        当抛出 KeyError 时,会自动列出当前系统中所有可用的技能名称(Available: ...),
        极大方便开发者排查技能名称拼写错误。
        """
        document = self.load(name)
        if document is None:
            available = ", ".join(self.skill_names) or "(none)"
            raise KeyError(f"Unknown skill '{name}'. Available: {available}")
        return document

    def render_index(self, *, include_scopes: Iterable[str] | None = None) -> str:
        """【核心方法】:将所有已注册技能的元数据渲染为轻量级的 YAML 目录索引。

        ======================================================================
        【业务场景与设计好处】:
        这个方法生成的文本会被 ContextBuilder 放入 System Prompt 的【稳定前缀(Stable Prefix)】中。
        它只向大模型透露:
        “系统具备哪些技能、各有什么用、什么时候应该用”,每个技能仅占 2~3 行 YAML。

        【生成内容示例】:
        ```markdown
        ## Skills Index
        以下是当前可按需读取的本地 SKILL.md 元数据。只有当当前场景明确需要时,才应读取对应 skill。
        ```yaml
        skills:
          - name: objection_handling
            description: 解决用户护肤嫌贵或嫌步骤繁琐的疑虑。
            when_to_use: 当用户表达预算有限、质疑效果或抱怨步骤过多时使用。
            materialization: scene
        ```
        ```
        【好处】:
        1. 极小体积:即使注册 20 个技能,索引也仅消耗 200 Token 左右;
        2. 高度静态:只要代码不发版,所有用户看到的 YAML 索引 100% 一致,稳稳命中云厂商前缀缓存！
        """
        descriptors = self.descriptors()
        if not descriptors:
            return ""

        allowed_scopes: set[str] | None = None
        if include_scopes is not None:
            allowed_scopes = {str(s).strip().lower() for s in include_scopes if str(s).strip()}

        filtered_descriptors = []
        for desc in descriptors:
            if not desc.name:
                continue
            scope = str((desc.metadata or {}).get("scope") or "main").strip().lower()
            if allowed_scopes is None:
                if scope == "subagent":
                    continue
            elif "all" not in allowed_scopes and scope not in allowed_scopes:
                continue
            filtered_descriptors.append(desc)

        if not filtered_descriptors:
            return ""

        payload = {
            "skills": [
                {
                    "name": desc.name,
                    "description": desc.description or "未提供描述。",
                    "when_to_use": desc.when_to_use or "当当前场景明确匹配该 skill 时使用。",
                    "materialization": desc.materialization,
                }
                for desc in filtered_descriptors
            ]
        }
        # 序列化为规范美观的 YAML 字符串,保留中文原生字符不转义
        yaml_text = yaml.safe_dump(
            payload,
            allow_unicode=True,
            sort_keys=False,
            default_flow_style=False,
        ).strip()
        return (
            "## Skills Index\n"
            "以下是当前可按需读取的本地 SKILL.md 元数据。只有当当前场景明确需要时，才应读取对应 skill。\n"
            "```yaml\n"
            f"{yaml_text}\n"
            "```"
        ).strip()

    def render_skill_body(self, name: str) -> str:
        """【核心方法】:根据技能名称,提取并渲染该技能完整的 Markdown 操作指南。

        ======================================================================
        【业务场景与设计好处】:
        当用户对话真正命中了某个技能场景(比如用户说“这瓶精华太贵了,不划算”触发了异议处理),
        ContextBuilder 才会调用此方法,把完整的 Markdown 指南(包含 10 条话术、心理安抚步骤等)
        提取出来,**临时挂载到当轮对话的动态尾部(Dynamic Tail)**。

        【生成内容示例】:
        ```markdown
        ## 当前已激活 Skill:objection_handling
        路径:/app/mojing/skills/objection_handling/SKILL.md

        ### 异议处理核心步骤:
        1. 首先共情用户对价格的敏感度,切忌直接反驳;
        2. 拆解单次使用成本(如每天仅需 3 元);
        3. 强调核心成分对敏感泛红的靶向修复价值...
        ```
        【好处】:
        按需加载(On-demand)。对话结束后立即注销,不常驻前缀,绝不污染通用前缀缓存。
        """
        document = self.require(name)
        body = document.body.strip()
        if not body:
            return ""
        return (
            f"## 当前已激活 Skill：{document.descriptor.name}\n"
            f"路径：{document.descriptor.path}\n\n"
            f"{body}"
        ).strip()
