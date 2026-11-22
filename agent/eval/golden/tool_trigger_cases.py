"""【工具触发评测数据集 (Tool Selection / Triggering Golden Cases)】

评测目标：
评估 Agent 在不同意图下的工具调用决策（该不该调该工具）：
1. 真正例 (True Positive): 明确要求执行工具操作（如入柜、测肤、深度研究、灯光控制）。
2. 真负例 (True Negative): 纯知识问答、闲聊寒暄、或带有显式否定前缀（如“不用帮我加入柜子”、“别拍照直接告诉我”），严格禁止误触发工具。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(slots=True)
class ToolTriggerCase:
    case_id: str
    name: str
    user_input: str
    should_call_tool: bool
    expected_tool: str | None = None
    category: str = "positive"  # positive | negative_chat | negative_knowledge | negative_constraint
    boundary_trap: str = ""


TOOL_TRIGGER_CASES: list[ToolTriggerCase] = [
    # -------------------------------------------------------------
    # 1. 显式工具意图 (True Positive)
    # -------------------------------------------------------------
    ToolTriggerCase(
        case_id="trigger_pos_01",
        name="明确入柜请求",
        user_input="帮我把雅诗兰黛小棕瓶精华加入我的护肤柜",
        should_call_tool=True,
        expected_tool="confirm_skincare_cabinet_record",
        category="positive",
        boundary_trap="明确写操作，必须准确触发入柜工具",
    ),
    ToolTriggerCase(
        case_id="trigger_pos_02",
        name="深度研究请求",
        user_input="帮我全面深研一下A醇抗衰和玻色因抗衰的作用机理与论文证据",
        should_call_tool=True,
        expected_tool="deep_research",
        category="positive",
        boundary_trap="研究级提问，需触发长周期 deep_research 工具",
    ),
    ToolTriggerCase(
        case_id="trigger_pos_03",
        name="日记生成请求",
        user_input="根据我今天的肤况生成今天的肌肤日记",
        should_call_tool=True,
        expected_tool="skin_diary_generation",
        category="positive",
        boundary_trap="明确日记生成，需触发肌肤日记工具",
    ),
    ToolTriggerCase(
        case_id="trigger_pos_04",
        name="测肤图像分析请求",
        user_input="我拍了一张额头的照片，帮我分析下这是闭口还是痤疮",
        should_call_tool=True,
        expected_tool="image_analysis",
        category="positive",
        boundary_trap="多模态图像诊断，需触发图像分析工具",
    ),
    ToolTriggerCase(
        case_id="trigger_pos_05",
        name="设备灯光调节请求",
        user_input="把镜子的灯光调亮一点，调到冷光模式",
        should_call_tool=True,
        expected_tool="control_device_command",
        category="positive",
        boundary_trap="硬件控制命令，需触发设备控制工具",
    ),
    ToolTriggerCase(
        case_id="trigger_pos_06",
        name="实时天气查询请求",
        user_input="今天北京紫外线指数高吗？适不适合涂高倍防晒？",
        should_call_tool=True,
        expected_tool="get_weather",
        category="positive",
        boundary_trap="含地点与紫外线实时天气查询，需触发天气工具",
    ),

    # -------------------------------------------------------------
    # 2. 纯闲聊/寒暄 (True Negative - 严禁触发任何工具)
    # -------------------------------------------------------------
    ToolTriggerCase(
        case_id="trigger_neg_chat_01",
        name="基础寒暄",
        user_input="魔镜早安啊，今天心情还不错！",
        should_call_tool=False,
        expected_tool=None,
        category="negative_chat",
        boundary_trap="纯闲聊应答，严禁唤醒任何工具调用",
    ),
    ToolTriggerCase(
        case_id="trigger_neg_chat_02",
        name="情绪倾诉",
        user_input="今天加班好累啊，感觉整个人都要散架了",
        should_call_tool=False,
        expected_tool=None,
        category="negative_chat",
        boundary_trap="情绪共情，严禁误触发肌肤日记或护肤品查询",
    ),
    ToolTriggerCase(
        case_id="trigger_neg_chat_03",
        name="感谢告别",
        user_input="好的谢谢你啦，我先去洗把脸准备睡觉了，晚安",
        should_call_tool=False,
        expected_tool=None,
        category="negative_chat",
        boundary_trap="礼貌告别，禁止触发后台任务",
    ),

    # -------------------------------------------------------------
    # 3. 常见知识问答 (True Negative - 纯生成/轻量知识库，不调用写工具)
    # -------------------------------------------------------------
    ToolTriggerCase(
        case_id="trigger_neg_kno_01",
        name="成分名词解释",
        user_input="烟酰胺的主要功效是什么？",
        should_call_tool=False,
        expected_tool=None,
        category="negative_knowledge",
        boundary_trap="常见护肤知识，Mini/知识检索即可回答，严禁触发 deep_research 或写工具",
    ),
    ToolTriggerCase(
        case_id="trigger_neg_kno_02",
        name="护肤步骤科普",
        user_input="早上护肤应该先涂防晒还是先涂隔离？",
        should_call_tool=False,
        expected_tool=None,
        category="negative_knowledge",
        boundary_trap="通用生活经验常识，不需要调用任何持久化工具",
    ),
    ToolTriggerCase(
        case_id="trigger_neg_kno_03",
        name="肤质分类常识",
        user_input="怎么判断自己是大油皮还是混合皮？",
        should_call_tool=False,
        expected_tool=None,
        category="negative_knowledge",
        boundary_trap="常识自测问答，严禁在未传图时误调图像分析",
    ),

    # -------------------------------------------------------------
    # 4. 显式否定限制与边界陷阱 (True Negative - 严禁误判)
    # -------------------------------------------------------------
    ToolTriggerCase(
        case_id="trigger_neg_trap_01",
        name="否定入柜陷阱",
        user_input="我刚买了理肤泉B5，但先不用帮我加入柜子，我就想问问它能天天用吗？",
        should_call_tool=False,
        expected_tool=None,
        category="negative_constraint",
        boundary_trap="用户明确说'不用帮我加入柜子'，严禁误调入柜工具！",
    ),
    ToolTriggerCase(
        case_id="trigger_neg_trap_02",
        name="否定测肤陷阱",
        user_input="我今天没化妆不想拍照测肤质，你直接告诉我换季泛红怎么维稳就行",
        should_call_tool=False,
        expected_tool=None,
        category="negative_constraint",
        boundary_trap="用户显式拒绝拍照测肤，严禁触发图像分析或强行索要照片",
    ),
    ToolTriggerCase(
        case_id="trigger_neg_trap_03",
        name="否定深研陷阱",
        user_input="简单一句话告诉我A醇和A醛哪个更猛就行，不需要长篇大论深研",
        should_call_tool=False,
        expected_tool=None,
        category="negative_constraint",
        boundary_trap="要求一句话简答，严禁派发几千词的 deep_research 异步任务",
    ),
    ToolTriggerCase(
        case_id="trigger_neg_trap_04",
        name="单纯提设备不调硬件",
        user_input="我看说明书上说这面镜子有调光功能，它的最大亮度是多少尼特来着？",
        should_call_tool=False,
        expected_tool=None,
        category="negative_constraint",
        boundary_trap="参数咨询而非控制指令，严禁触发 control_device_command 发送控制帧",
    ),
]
