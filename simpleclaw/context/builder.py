"""ContextBuilder — 为 LLM 组装 provider-neutral runtime items(跨厂商通用的运行时输入项)。

==============================================================================
【模块核心架构与设计哲学】
==============================================================================
在传统的简易 LLM 对话中,开发者通常用简单的字符串拼接(f"{system_prompt}\n{history}")把提示词塞给模型。
但在企业级 Agent(如本魔镜护肤系统)中,这种粗暴做法会导致三大致命缺陷：
1. 【Prompt Cache(前缀缓存)击穿】：云厂商(火山方舟/Claude/OpenAI)对 System Prompt 前缀提供高达 80%~90% 的缓存折扣和 50% 延迟优化。如果提示词随便变动,每轮都会发生 Cache Miss,推理成本暴增。
2. 【上下文膨胀与图片 Token 浪费】：用户在多轮对话中可能发了多张高清自拍。如果把历史图片在每一轮反复塞给大模型,每张图动辄消耗上千 Token,不仅极其昂贵,还会导致模型注意力分散(Lost in the Middle)。
3. 【注意力漂移与遗忘】：大模型容易被冗长的历史对话带偏,遗忘关键事实(如用户是重度敏感肌)。需要专门的“注意力注入机制(Attention Packets)”,精准在当前轮次的最关键位置(如最后一条用户消息前)插入高强度的注意力提醒。

为了解决上述问题,ContextBuilder 实现了严谨的【冷热分离架构】：
1. 稳定前缀(Stable Prefix)：高度静态、所有用户/所有会话共享的通用人设、规则与技能目录(Index),全力命中 Prefix Cache。
2. 动态尾部(Dynamic Tail)：用户专属的长期人设(USER.md/SOUL.md)、当前场景按需激活的详细技能指令(Active Skill Body),随用随加。
3. 对话历史净化(History Sanitation)：将非当前轮的历史大图替换为文本占位符(如 "[用户已上传图片]"),仅本轮上传的自拍保持原图多模态结构。
4. 注意力冒泡(Attention Bubbling)：将时效性极强的任务提醒、设备事件、肤况变化插入到紧贴生成点的最佳位置。

==============================================================================
【标准使用示例】
==============================================================================
```python
# 1. 初始化 ContextBuilder(注入静态部分与各层 Provider)
builder = ContextBuilder(
    stable_sections=["# 魔镜助手\n你是一个专业护肤顾问...", "# 安全红线\n严禁向用户推荐处方药..."],
    stable_prompt_providers=[global_tool_definition_provider],
    dynamic_context_providers=[user_memory_provider, skin_profile_provider],
    skill_registry=my_skill_registry,
    include_skill_index=True,  # 允许将技能清单编入稳定前缀
    tenant_key="user_1001",
)

# 2. 在多轮 ReAct 循环或对话入口处组装当前轮次的输入项
runtime_items = await builder.build_runtime_items(
    history=session.messages,  # 过去几轮的历史 Message 列表
    dynamic_context_sections=[ContextSection(content="## 今日天气\n北京 晴 干燥 紫外线弱")],
    query="我今天脸颊有点泛红,怎么护肤？",
)

# 3. 传给 LLMProvider 进行流式生成
async for chunk in llm.stream(runtime_items):
    print(chunk.delta, end="")
```
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from simpleclaw.core.messages import AssistantMessage, ToolResultMessage, UserMessage
from simpleclaw.safety.untrusted import fence_untrusted
from simpleclaw.context.emission import AttentionEmissionRecord, AttentionEmissionStore, now_ms
from simpleclaw.context.providers import (
    AttentionPacket,
    AttentionProvider,
    ContextBuildContext,
    ContextSection,
    DynamicContextProvider,
    StablePromptProvider,
)
from simpleclaw.llm.adapters.chat import runtime_items_to_chat
from simpleclaw.runtime.items import (
    RuntimeFunctionOutputItem,
    RuntimeInputItem,
    RuntimeMessageItem,
    assistant_message_to_runtime_items,
    chat_content_to_runtime,
)
from simpleclaw.skills import SkillRegistry

# 历史图片被替换后的统一文本占位符
_HISTORICAL_IMAGE_PLACEHOLDER = "[用户已上传图片]"


class ContextBuilder:
    """上下文构造器：组装对话消息,并对系统提示词进行严谨的稳定前缀/动态尾部拆分。

    核心职责：
    1. 构建规范的 System Prompt(区分 Cacheable 的稳定前缀与每轮计算的动态尾部)。
    2. 过滤历史长对话中的大图,节省多模态 Token。
    3. 管理场景技能(Skills)的激活与注销。
    4. 收集注意力包(Attention Packets)并根据生命周期策略(如仅提醒一次、直到变更、周期提醒)去重后定向注入。
    """

    # 段落之间的标准分隔符,确保 Markdown 各层级标题间隙清晰
    _SEP = "\n\n---\n\n"

    def __init__(
        self,
        stable_sections: list[str],
        *,
        stable_prompt_providers: list[StablePromptProvider] | None = None,
        dynamic_context_providers: list[DynamicContextProvider] | None = None,
        attention_providers: list[AttentionProvider] | None = None,
        skill_registry: SkillRegistry | None = None,
        include_skill_index: bool = False,
        attention_emission_store: AttentionEmissionStore | None = None,
        tenant_key: str = "__default__",
        cache_lane: str = "agent",
        cache_session_key: str = "",
        prefix_cache_tenant_key: str | None = None,
        prefix_cache_session_key: str | None = None,
    ) -> None:
        """初始化 ContextBuilder 实例。

        【参数详解与意义】:
        Args:
            stable_sections:
                【类型】list[str],稳定文本段落列表。
                【用法】例如传入 `["# 基础人设\n你是魔镜智能护肤顾问...", "# 全局边界\n严禁给出医疗处方..."]`。
                【意义与好处】这部分内容是绝对固定的,所有用户在任何时间都一致,是构成云厂商 Prompt Cache 的基石。

            stable_prompt_providers:
                【类型】list[StablePromptProvider] | None,可选的稳定提示词提供者列表。
                【用法】适用于“内容长久不变,但需要异步从文件或配置中心读取一次”的段落。
                【意义与好处】插件化解耦,避免将所有固定文本硬编码在初始化参数中。

            dynamic_context_providers:
                【类型】list[DynamicContextProvider] | None,动态上下文提供者列表。
                【用法】例如传入 `[UserMemoryProvider(), SkinProfileProvider()]`。
                【意义与好处】每轮对话实时拉取：从数据库查当前用户的画像、肤质、护肤柜产品,生成动态尾部。

            attention_providers:
                【类型】list[AttentionProvider] | None,注意力提醒提供者列表。
                【用法】例如传入 `[DeviceLightEventProvider(), DelayedTaskNotificationProvider()]`。
                【意义与好处】将时效性极强的事件(如“镜子刚拍了一张图待分析”)动态插入到最容易引起模型注意的位置。

            skill_registry:
                【类型】SkillRegistry | None,本地技能注册表。
                【用法】管理系统支持的所有 `SKILL.md`(如“异议处理”、“敏感肌护理指导”)。
                【意义与好处】让系统拥有扩展能力,支持只把目录放入前缀,具体技能按需激活。

            include_skill_index:
                【类型】bool,默认 False。
                【用法】设置为 True 时,会自动将已注册的所有技能索引(名称与使用时机)追加到稳定前缀末尾。
                【意义与好处】让大模型对可用技能有全局感知,又不会过早暴露技能正文从而破坏缓存。

            attention_emission_store:
                【类型】AttentionEmissionStore | None,注意力包发放记录持久化存储(如 Redis/PG 存储)。
                【用法】记录“某个注意力提醒已经向用户发过几次、最后一次是什么时候”。
                【意义与好处】支持跨进程、跨轮次的注意力去重(例如“until_changed”只在状态改变时提醒一次,防止大模型每轮都被重复唠叨)。

            tenant_key:
                【类型】str,租户或用户标识,默认为 `"__default__"`。
                【用法】如 `"user_1001"` 或 `"tenant_abc"`。
                【意义与好处】数据隔离标识,确保拉取动态记忆时不会串号。

            cache_lane:
                【类型】str,缓存泳道标识,默认为 `"agent"`。
                【用法】区分不同的缓存业务场景(如 `"agent"` 主链路、`"subagent"` 深度调研链路)。

            cache_session_key:
                【类型】str,当前会话在缓存系统中的 Session Key。

            prefix_cache_tenant_key:
                【类型】str | None,若指定,则在前缀缓存元数据中使用该共享租户 ID。
                【意义与好处】实现跨同类租户复用前缀缓存,进一步提高云厂商 Prompt Cache 命中率。

            prefix_cache_session_key:
                【类型】str | None,若指定,则在前缀缓存元数据中使用该共享会话 ID。
        """
        self._stable_sections = stable_sections
        self._stable_prompt_providers = list(stable_prompt_providers or [])
        self._dynamic_context_providers = list(dynamic_context_providers or [])
        self._attention_providers = list(attention_providers or [])
        self._skill_registry = skill_registry
        self._include_skill_index = include_skill_index
        self._attention_emission_store = attention_emission_store
        self._tenant_key = tenant_key
        self._cache_lane = cache_lane
        self._cache_session_key = cache_session_key

        # 业务提供者使用真实的租户标识；只有前缀缓存元数据可以显式指向共享身份
        self._prefix_cache_tenant_key = (
            tenant_key
            if prefix_cache_tenant_key is None
            else prefix_cache_tenant_key
        )
        self._prefix_cache_session_key = (
            cache_session_key
            if prefix_cache_session_key is None
            else prefix_cache_session_key
        )

        # 内存型注意力包去重状态(当没有外部持久化 store 时保底使用)
        self._attention_signatures: dict[str, str] = {}
        self._attention_counts: dict[str, int] = {}

        # 当前已激活的场景技能字典：{skill_name: rendered_markdown_body}
        self._active_scene_skills: dict[str, str] = {}

    @property
    def skill_registry(self) -> SkillRegistry | None:
        """获取当前绑定的技能注册表实例。"""
        return self._skill_registry

    @property
    def active_skill_names(self) -> list[str]:
        """获取当前已激活并生效的所有场景技能名称列表。"""
        return list(self._active_scene_skills)

    def activate_skill(self, name: str) -> str:
        """激活一个特定的场景技能,使其在后续的 build_runtime_items() 中生效。

        【执行机制】:
        1. 检查注册表并读取该技能的元数据(`descriptor`)。
        2. 若技能模式为 `"scene"`(常驻场景技能),渲染其完整正文,并存入 `_active_scene_skills`,
           该正文将在后续轮次自动追加到 System Prompt 的动态尾部(Dynamic Tail)。
        3. 若技能模式为 `"observation"`(单次观测技能),仅返回其类型,不进行常驻。

        【返回值】:
            str: 技能的具体物化模式(`"scene"` 或 `"observation"`)。
        """
        if self._skill_registry is None:
            raise RuntimeError("skill registry is not configured on this ContextBuilder")

        document = self._skill_registry.require(name)
        materialization = document.descriptor.materialization
        if materialization == "scene":
            self._active_scene_skills[document.descriptor.name] = self._skill_registry.render_skill_body(
                document.descriptor.name
            )
        return materialization

    def deactivate_skill(self, name: str) -> None:
        """注销/关闭一个场景技能。

        注销后,该技能的详细指南将不再注入到动态尾部,及时释放上下文 Token。
        """
        self._active_scene_skills.pop(str(name or "").strip(), None)

    def clear_active_skills(self) -> None:
        """清空当前所有已激活的场景技能,重置上下文为基础状态。"""
        self._active_scene_skills.clear()

    def render_skill_body(self, name: str) -> str:
        """根据技能名称,从注册表中单独渲染出该技能的 Markdown 正文内容。"""
        if self._skill_registry is None:
            raise RuntimeError("skill registry is not configured on this ContextBuilder")
        return self._skill_registry.render_skill_body(name)

    def set_attention_emission_store(self, store: AttentionEmissionStore | None) -> None:
        """动态配置或切换注意力持久化存储后端。"""
        self._attention_emission_store = store

    async def build_chat_projection(
        self,
        history: list,
        *,
        dynamic_context_sections: list[ContextSection] | None = None,
        attention_packets: list[AttentionPacket] | None = None,
        metadata: dict[str, Any] | None = None,
        query: str = "",
    ) -> list[dict]:
        """将内部通用的 RuntimeInputItem 投影为标准的 Chat 消息字典列表(OpenAI 兼容格式)。

        【用法与意义】:
        主要用于单元测试(如 assertions 断言)以及开发者控制台的实时调试展示。
        生产环境可以直接用 build_runtime_items() 送入大模型适配器。

        Args:
            history: 对话历史消息列表(`UserMessage`, `AssistantMessage`, `ToolResultMessage`)。
            dynamic_context_sections: 本轮显式传入的动态上下文小节。
            attention_packets: 本轮显式传入的高优先级注意力小包。
            metadata: 调用方附加的元数据字典。
            query: 用户当前轮次输入的原始问题(可作为向量或全文检索的 query)。

        Returns:
            list[dict]: 形如 `[{"role": "system", "content": "..."}, {"role": "user", "content": "..."}]` 的标准消息列表。
        """
        runtime_items = await self.build_runtime_items(
            history,
            dynamic_context_sections=dynamic_context_sections,
            attention_packets=attention_packets,
            metadata=metadata,
            query=query,
        )
        return runtime_items_to_chat(runtime_items)

    async def build_runtime_items(
        self,
        history: list,
        *,
        dynamic_context_sections: list[ContextSection] | None = None,
        attention_packets: list[AttentionPacket] | None = None,
        metadata: dict[str, Any] | None = None,
        query: str = "",
    ) -> list[RuntimeInputItem]:
        """【核心方法】：将多源上下文与对话历史组装为与大模型厂商解耦的通用运行时输入项列表。

        ======================================================================
        【参数解析】:
        Args:
            history (list):
                ReactLoop 中的历史消息列表,包含 UserMessage、AssistantMessage、ToolResultMessage。
                【示例】[UserMessage("我脸颊发红"), AssistantMessage(content="..."), ...]
            dynamic_context_sections (list[ContextSection] | None):
                本轮调用方显式提供的动态上下文分段(如当前天气、设备当前灯光亮度等实时信息)。
            attention_packets (list[AttentionPacket] | None):
                本轮临时触发的突发高优先级注意力包(如硬件按键拍照回执、后台任务完成事件)。
            metadata (dict[str, Any] | None):
                透传给下游 Provider 和大模型的元数据(如会话 ID、请求 TraceId 等)。
            query (str):
                用户本轮最新提问纯文本。Provider 可以拿这个 query 异步去搜向量库或知识库。

        Returns:
            list[RuntimeInputItem]: 组装完成的内部消息项列表(包含 System、User、Assistant、ToolOutput 等)。

        ======================================================================
        【内部六大执行阶段详细解析与举例】:
        1. 构建上下文元对象(ContextBuildContext)：封装历史、租户、会话和活跃技能。
        2. 组装稳定前缀(Stable Prefix)：通用人设 + 技能索引目录 + 稳定提供者文本,专为命中前缀缓存优化。
        3. 组装动态尾部(Dynamic Tail)：用户专属画像 + 实时天气/状态 + 激活的技能正文。
        4. 合并并生成 System Message Item：同时打上前缀缓存追踪元数据。
        5. 注意力包分类与冒泡(Attention Packets Classification)：按优先级排序,分拣到不同插入位置。
        6. 历史消息净化(History Sanitation)：
           - 最后一条用户消息之前：插入 "before_last_user" 注意力包。
           - 历史用户消息：将其中的大体积图片剥离,降级为 "[用户已上传图片]",唯独最新用户消息保留真实图片。
           - 连续 Assistant 消息去重：合并或过滤重复前缀。
           - 工具返回消息：只对最新轮次保留多媒体,历史轮次只保留文本结论。
        """
        # 阶段 1：构建全局共享的上下文编译容器(ContextBuildContext)
        # 传递给下属所有的 Provider,让它们能拿到历史消息、用户 query 和租户标识进行针对性检索
        ctx = ContextBuildContext(
            history=history,
            query=query,
            tenant_key=self._tenant_key,
            cache_lane=self._cache_lane,
            cache_session_key=self._cache_session_key,
            metadata=metadata or {},
            active_skills=self.active_skill_names,
        )

        # ----------------------------------------------------------------------
        # 阶段 2：组装【稳定前缀(Stable Prefix)】
        # ----------------------------------------------------------------------
        # 目标：这一部分必须跨会话、跨轮次高度稳定！确保 100% 命中大模型厂商的 Prompt Prefix Cache！
        # 举例内容：
        #   - 基础人设："# Role\n你是魔镜智能护肤助理..."
        #   - 核心红线："# Redline\n严禁直接做出医疗病理诊断,严禁向用户虚假推荐处方药品..."
        #   - 技能目录："## Skills Index\n- objection_handling: 解决用户护肤嫌贵嫌麻烦的问题..."
        stable_parts = [s for s in self._stable_sections if s and s.strip()]

        # 如果开启了 include_skill_index,将注册表中的所有技能简短目录追加到前缀中
        if self._include_skill_index and self._skill_registry is not None:
            skill_index = self._skill_registry.render_index()
            if skill_index:
                stable_parts.append(skill_index)

        # 遍历所有稳定提示词提供者,收集额外的常驻段落
        for provider in self._stable_prompt_providers:
            sections = await provider.collect_stable_prompt(ctx)
            stable_parts.extend(
                section.content
                for section in sections
                if section.content and section.content.strip()
            )
        # 用统一分隔符连接为完整的稳定前缀字符串
        stable_prefix = self._SEP.join(stable_parts)

        # ----------------------------------------------------------------------
        # 阶段 3：组装【动态尾部(Dynamic Tail)】
        # ----------------------------------------------------------------------
        # 目标：存放当前用户特有、随时间或场景变化的上下文,绝不污染稳定前缀！
        # 举例内容：
        #   - 外部传入的动态数据(dynamic_context_sections)：如 "## 实时环境\n当前城市：北京,气温 22℃,湿度 30%"
        #   - 动态 Provider 收集的数据：如根据 query 刚查出来的用户画像 "## 用户肤况\nT区易出油,耐受度：中等"
        #   - 当前场景激活的技能手册(active_scene_skills)：如 "## 异议处理指南\n第一步：倾听用户诉求..."
        dynamic_parts = [
            section.content
            for section in dynamic_context_sections or []
            if section.content and section.content.strip()
        ]

        # 从动态提供者异步拉取(如从 PostgreSQL 或 Redis 查询的用户专属画像、护肤柜清单)
        for provider in self._dynamic_context_providers:
            sections = await provider.collect_dynamic_context(ctx)
            dynamic_parts.extend(
                section.content
                for section in sections
                if section.content and section.content.strip()
            )

        # 追加当前场景已激活技能的完整正文
        dynamic_parts.extend(
            content
            for content in self._active_scene_skills.values()
            if content and content.strip()
        )

        dynamic_parts = [s for s in dynamic_parts if s and s.strip()]
        dynamic_tail = self._SEP.join(dynamic_parts)

        # ----------------------------------------------------------------------
        # 阶段 4：生成完整的 System Prompt 并打上前缀缓存追踪元数据
        # ----------------------------------------------------------------------
        full_prompt = self._SEP.join(p for p in [stable_prefix, dynamic_tail] if p)

        result: list[RuntimeInputItem] = []

        if full_prompt:
            # 将合并后的提示词封装为 role="system" 的消息项
            # 在 metadata 中完整记录前缀和尾部,方便下游 Adapter 向上游云厂商上报 Cache Breakpoint(缓存断点)
            result.append(RuntimeMessageItem(
                role="system",
                content=full_prompt,
                metadata={
                    "cache_stable_prefix": stable_prefix,
                    "cache_dynamic_tail": dynamic_tail,
                    "cache_tenant_key": self._prefix_cache_tenant_key,
                    "cache_lane": self._cache_lane,
                    "cache_session_key": self._prefix_cache_session_key,
                },
            ))

        # ----------------------------------------------------------------------
        # 阶段 5：定位最后一条用户消息,并按插入位置分拣注意力包(Attention Packets)
        # ----------------------------------------------------------------------
        # 背景：大模型生成文本时,距离生成点(即 Prompt 末尾或最新用户问题处)越近的内容,模型注意力越集中。
        # 因此,ContextBuilder 支持将关键提醒“冒泡”到最新用户消息的前后,避免被淹没。
        last_user_idx: int | None = None
        for i, msg in enumerate(history):
            if isinstance(msg, UserMessage):
                last_user_idx = i

        # 收集并去重所有需要发放的注意力包
        packets = await self._collect_attention_packets(
            ctx,
            attention_packets=attention_packets,
        )

        # 分类 1：要求插入在“最后一条用户消息紧前方”的注意力包(最容易引起模型重视！)
        before_last_user_packets = [
            packet for packet in packets
            if packet.placement == "before_last_user" and last_user_idx is not None
        ]
        # 分类 2：要求插入在“所有历史消息之后”的注意力包
        after_history_packets = [
            packet for packet in packets
            if packet.placement == "after_history"
            or (packet.placement == "before_last_user" and last_user_idx is None)
        ]
        # 分类 3：要求插入在“整个 Prompt 最末尾”的尾部包
        tail_packets = [
            packet for packet in packets
            if packet.placement == "tail"
        ]

        # ----------------------------------------------------------------------
        # 阶段 6：逐条遍历对话历史,执行【历史消息净化】与【注意力冒泡】
        # ----------------------------------------------------------------------
        for idx, msg in enumerate(history):
            # ---------- 分支 A：用户消息(UserMessage) ----------
            if isinstance(msg, UserMessage):
                # 如果当前遍历到了最后一条用户消息,在此处完成注意力冒泡：
                # 紧贴用户最新提问前,插入高优先级的状态提醒(如："注意：用户的自拍分析已返回...")
                if idx == last_user_idx:
                    result.extend(_render_attention_packets_as_runtime(before_last_user_packets))

                content = msg.content
                # 核心防膨胀逻辑：如果不是最后一条用户消息(即属于以前的历史对话),
                # 必须调用 _replace_historical_images,将其中的真实图片剥离替换为 "[用户已上传图片]",
                # 避免重复消耗巨大的多模态 Token！只有当前轮次才保留真实图片。
                if idx != last_user_idx:
                    content = _replace_historical_images(content)

                metadata = {"chat_content_ref": content} if isinstance(content, list) else {}
                result.append(RuntimeMessageItem(
                    role="user",
                    content=chat_content_to_runtime(content),
                    metadata=metadata,
                ))

            # ---------- 分支 B：助理消息(AssistantMessage) ----------
            elif isinstance(msg, AssistantMessage):
                # 连续 Assistant 消息去重：如果历史轮次中存在连续的纯文本 AssistantMessage(未调工具),
                # 仅保留最后一条完整的回复,过滤掉中间的前置开场白,保持上下文精炼。
                if last_user_idx is not None and idx < last_user_idx and _is_followed_by_assistant(history, idx):
                    continue

                # 转换助理消息,包含文字和 tool_calls
                result.extend(assistant_message_to_runtime_items(
                    msg,
                    message_id=f"history:assistant:{idx}",
                ))

            # ---------- 分支 C：工具执行结果消息(ToolResultMessage) ----------
            elif isinstance(msg, ToolResultMessage):
                # 媒体隔离：只有最新一轮用户提问之后产生的 Tool 多媒体数据(如刚生成的对比图),才保留真实引用；
                # 早期历史轮次中的工具返回,清空多媒体附件,防止旧图在上下文里长期累积。
                media = list(msg.media) if last_user_idx is not None and idx > last_user_idx else []
                result.append(RuntimeFunctionOutputItem(
                    call_id=msg.call_id,
                    output=fence_untrusted("tool_result", msg.content),
                    media=media,
                ))

        # 追加放置在历史消息末尾的注意力包
        result.extend(_render_attention_packets_as_runtime(after_history_packets))
        # 追加放置在最末端的尾部注意力包
        result.extend(_render_attention_packets_as_runtime(tail_packets))

        return result

    async def _collect_attention_packets(
        self,
        ctx: ContextBuildContext,
        *,
        attention_packets: list[AttentionPacket] | None,
    ) -> list[AttentionPacket]:
        """收集、排序并过滤所有来源的注意力包(Attention Packets)。

        执行流程：
        1. 收集直接通过参数传入的显式包。
        2. 遍历所有注册的 AttentionProvider,异步收集各领域事件包。
        3. 按 `(priority, 注册先后顺序)` 进行严格升序排序(数值越小优先级越高)。
        4. 经过 `_should_emit_attention_packet` 校验生命周期(排除已发过且未变化的重复提醒)。
        """
        packets: list[tuple[int, AttentionPacket]] = []
        order = 0

        def add(packet: AttentionPacket) -> None:
            nonlocal order
            packets.append((order, packet))
            order += 1

        for packet in attention_packets or []:
            add(packet)

        for provider in self._attention_providers:
            for packet in await provider.collect_attention(ctx):
                add(packet)

        # 过滤掉内容为空的无效包,并按优先级稳定排序
        sorted_packets = [
            packet
            for _, packet in sorted(packets, key=lambda item: (item[1].priority, item[0]))
            if _has_attention_content(packet)
        ]
        # 生命周期与防重发放校验
        return [
            packet
            for packet in sorted_packets
            if await self._should_emit_attention_packet(ctx, packet)
        ]

    async def _should_emit_attention_packet(
        self,
        ctx: ContextBuildContext,
        packet: AttentionPacket,
    ) -> bool:
        """判断一个注意力包当前是否应该被发射到 Prompt 中。

        若配置了外部持久化 store,则走跨请求的持久化校验；否则使用当前实例的内存字典校验。
        """
        if self._attention_emission_store is not None:
            return await self._should_emit_attention_packet_with_store(ctx, packet)
        return self._should_emit_attention_packet_in_memory(packet)

    def _should_emit_attention_packet_in_memory(self, packet: AttentionPacket) -> bool:
        """基于内存字典校验注意力包生命周期(单实例本地兜底方案)。

        【支持的四大生命周期(lifetime)】:
        1. "one_turn"：仅在本轮临时注入一次,立即失效。
        2. "always"：每一轮都必须注入(如紧急安全告警)。
        3. "until_changed"：状态未发生改变时只提醒一次；一旦状态内容哈希改变,再次提醒。
           【举例】用户网络状态离线,提醒一次；只要一直是离线,后续轮次不重复啰嗦；直到变为在线才再次发射。
        4. "periodic"：按指定轮次周期性提醒(如每隔 3 轮提醒一次用户打卡)。
        """
        lifetime = packet.lifetime
        if lifetime in {"one_turn", "always"}:
            return True

        key = _attention_packet_key(packet)
        signature = _attention_packet_signature(packet)
        previous = self._attention_signatures.get(key)

        if lifetime == "until_changed":
            if previous == signature:
                return False  # 内容完全没变,抑制发射
            self._attention_signatures[key] = signature
            return True

        if lifetime == "periodic":
            count = self._attention_counts.get(key, 0) + 1
            self._attention_counts[key] = count
            interval = _attention_packet_interval(packet)
            changed = previous != signature
            if changed:
                self._attention_signatures[key] = signature
                return True
            # 按设定的间隔模运算周期发射
            if interval <= 1 or count % interval == 0:
                return True
            return False

        return True

    async def _should_emit_attention_packet_with_store(
        self,
        ctx: ContextBuildContext,
        packet: AttentionPacket,
    ) -> bool:
        """基于持久化存储(AttentionEmissionStore)的分布式跨节点去重校验。

        即使系统进行了重启,或者请求被负载均衡分发到了不同的 Worker 进程,
        也能准确知道这个注意力事件历史累计发放了几次、最后一次是在什么时候,杜绝跨节点重复骚扰。
        """
        lifetime = packet.lifetime
        if lifetime in {"one_turn", "always"}:
            return True

        store = self._attention_emission_store
        if store is None:
            return self._should_emit_attention_packet_in_memory(packet)

        key = _attention_emission_key(ctx, packet)
        signature = _attention_packet_signature(packet)
        previous = await store.get(key)
        seen_count = int(previous.seen_count if previous else 0) + 1
        emitted_count = int(previous.emitted_count if previous else 0)
        previous_signature = previous.signature if previous else ""
        changed = previous_signature != signature

        if lifetime == "until_changed":
            should_emit = previous is None or changed
        elif lifetime == "periodic":
            interval = _attention_packet_interval(packet)
            should_emit = previous is None or changed or interval <= 1 or seen_count % interval == 0
        else:
            should_emit = True

        emitted_at = now_ms() if should_emit else previous.last_emitted_at_ms if previous else None
        record = AttentionEmissionRecord(
            key=key,
            tenant_key=ctx.tenant_key,
            session_key=ctx.cache_session_key,
            cache_lane=ctx.cache_lane,
            source=packet.source,
            placement=packet.placement,
            role=packet.role,
            signature=signature if should_emit or previous is None else previous_signature,
            seen_count=seen_count,
            emitted_count=emitted_count + (1 if should_emit else 0),
            last_seen_at_ms=now_ms(),
            last_emitted_at_ms=emitted_at,
            metadata=dict(packet.metadata or {}),
        )
        await store.save(record)
        return should_emit


# ============================================================================
# 辅助函数：历史图片剥离、格式转换与签名计算
# ============================================================================

def _replace_historical_images(content):
    """【将历史多模态消息中的图片替换为文本占位符】

    业务背景与意义:
    只有当前轮次(最新一次)的用户提问,才需要将真实的多模态图片数据(image_url / 图像 base64)发送给 LLM 进行理解。
    之前轮次的历史图片,其分析结论通常已经被记录在对话文本、图片分析表或用户画像(USER.md)中了；
    在后续轮次中,不应该把历史图片反复重发给大模型(否则 Token 消耗和网络请求体会极其庞大)。

    【举例说明】:
    输入 content:
        [{"type": "text", "text": "看看我这张自拍"}, {"type": "image_url", "image_url": {"url": "https://...高清自拍.jpg"}}]
    输出经过剥离后的文本:
        "看看我这张自拍\n[用户已上传图片]"
    """
    # 如果 content 不是列表(例如只是一个普通的纯文本字符串 "你好"),
    # 说明没有包含多模态复杂结构,无需做任何处理,直接原样返回。
    if not isinstance(content, list):
        return content

    text_parts: list[str] = []
    image_count = 0

    for item in content:
        if not isinstance(item, dict):
            text = str(item).strip()
            if text:
                text_parts.append(text)
            continue

        item_type = item.get("type")

        # 兼容 OpenAI / Anthropic 等多模态格式中的图片元素
        if item_type in {"image_url", "input_image"} or "image_url" in item:
            image_count += 1
            continue

        # 提取标准文本元素
        if item_type in {"text", "input_text"}:
            text = str(item.get("text") or "").strip()
            if text:
                text_parts.append(text)
            continue

        # 兜底提取可能存在的 text 字段
        text = str(item.get("text") or "").strip()
        if text:
            text_parts.append(text)

    # 如果存在被剥离的图片,在末尾追加友好的文本占位符
    if image_count:
        text_parts.append(
            _HISTORICAL_IMAGE_PLACEHOLDER
            if image_count == 1
            else f"{_HISTORICAL_IMAGE_PLACEHOLDER} x{image_count}"
        )

    return "\n".join(text_parts).strip() or _HISTORICAL_IMAGE_PLACEHOLDER


def _is_followed_by_assistant(messages: list, index: int) -> bool:
    """判断当前这条纯文本 AssistantMessage 是否被另一条 AssistantMessage 紧跟。

    用于多轮历史压缩去重：如果在历史轮次中出现连续的助手开场白与正式回复,
    过滤掉冗余的前缀中间态,只保留最终的完整回复。
    """
    msg = messages[index] if 0 <= index < len(messages) else None
    if not isinstance(msg, AssistantMessage) or msg.tool_calls:
        return False
    return index + 1 < len(messages) and isinstance(messages[index + 1], AssistantMessage)


def _has_attention_content(packet: AttentionPacket) -> bool:
    """检查注意力包是否包含有效内容,过滤掉空白包。"""
    content = packet.content
    if isinstance(content, str):
        return bool(content.strip())
    return bool(content)


def _render_attention_packets_as_runtime(packets: list[AttentionPacket]) -> list[RuntimeMessageItem]:
    """批量将一组 AttentionPacket 渲染为大模型通用的 RuntimeMessageItem 列表。"""
    return [_render_attention_packet_as_runtime(packet) for packet in packets]


def _render_attention_packet_as_runtime(packet: AttentionPacket) -> RuntimeMessageItem:
    """将单个 AttentionPacket 转换为标准的 RuntimeMessageItem。

    若角色为 system 且包含多模态复杂内容,降级为 user 角色,保证各平台 API 兼容性。
    并在 metadata 中完整注入追踪标签。
    """
    role = packet.role
    if role == "system" and isinstance(packet.content, list):
        role = "user"
    return RuntimeMessageItem(
        role=role,
        content=chat_content_to_runtime(packet.content),
        metadata={
            "attention_source": packet.source,
            "attention_lifetime": packet.lifetime,
            "attention_placement": packet.placement,
            "attention_priority": packet.priority,
            **dict(packet.metadata or {}),
        },
    )


def _attention_packet_key(packet: AttentionPacket) -> str:
    """生成注意力包的去重逻辑键(由来源、位置、角色及业务主体键拼接而成)。"""
    subject_key = _attention_packet_subject_key(packet)
    base = f"{packet.source}:{packet.placement}:{packet.role}"
    return f"{base}:{subject_key}" if subject_key else base


def _attention_packet_subject_key(packet: AttentionPacket) -> str:
    """从元数据中提取业务主体唯一标识(如 task_id、event_id、work_item_id 等)。"""
    metadata = packet.metadata or {}
    for key in ("emission_key", "subject_id", "task_id", "event_id", "work_item_id"):
        value = str(metadata.get(key) or "").strip()
        if value:
            return f"{key}={value}"
    return ""


def _attention_emission_key(ctx: ContextBuildContext, packet: AttentionPacket) -> str:
    """生成分布式存储层(Redis/PG)使用的全局唯一命名空间去重键。"""
    tenant = str(ctx.tenant_key or "__default__").strip() or "__default__"
    session = str(ctx.cache_session_key or "__global__").strip() or "__global__"
    lane = str(ctx.cache_lane or "agent").strip() or "agent"
    return f"{tenant}:{session}:{lane}:{_attention_packet_key(packet)}"


def _attention_packet_signature(packet: AttentionPacket) -> str:
    """对注意力包的内容与元数据计算 SHA-256 哈希签名。

    用于生命周期为 "until_changed" 的包：哈希值不变说明内容没变,无需重复向大模型重复发射。
    """
    payload = {
        "content": packet.content,
        "metadata": packet.metadata,
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _attention_packet_interval(packet: AttentionPacket) -> int:
    """提取周期性注意力包(periodic)的发射轮次间隔,默认保底为 1。"""
    raw = packet.metadata.get("interval", packet.metadata.get("period", 1))
    try:
        return max(1, int(raw))
    except (TypeError, ValueError):
        return 1
