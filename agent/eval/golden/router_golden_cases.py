"""
【32条分级路由黄金评测数据集 (4-Lane Intent Tiering Golden Benchmark)】

================================================================================
【核心定位】:
针对魔镜 4-Lane 分级意图路由器（CHAT / KNOWLEDGE / ACTION / HARD）的黄金标准测试集。
覆盖真实自然口语、边界混淆对抗、多轮上下文承接（如邀拍同意），
用于防止意图漂移（Routing Drift）、杜绝轻量问答误走 Pro 击穿成本，并保证复杂工具流绝不漏判。

用例结构 (共 32 条):
1. CHAT_CASES (8 条): 纯寒暄、应答、礼貌用语（无问句、无护肤专业实体）
2. KNOWLEDGE_CASES (8 条): 高频护肤科普、成分搭配、护肤步骤（无硬件动作、不查柜、不查具体私有库）
3. ACTION_CASES (8 条): 灯光场景预设、亮度/色温调节、音量控制（严禁误入拍照与护肤知识）
4. HARD_CASES (8 条): 查柜/入柜、查成分公开专论、查天气、图像回传、进度轮询、多轮邀拍承接
================================================================================
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from Mojing.agent.router import RouteLane


@dataclass(slots=True)
class RouterGoldenCase:
    case_id: str
    category: str  # chat | knowledge | action | hard
    name: str
    user_input: str
    expected_lane: RouteLane
    last_assistant_reply: str | None = None
    media: list[str] = field(default_factory=list)
    boundary_trap: str = ""  # 说明防范的误判陷阱


ROUTER_GOLDEN_CASES: list[RouterGoldenCase] = [
    # =========================================================================
    # 1. CHAT (闲聊路 - Mini 直答，无工具) 8 条
    # =========================================================================
    RouterGoldenCase(
        case_id="route_chat_01",
        category="chat",
        name="基础招呼问候",
        user_input="你好呀",
        expected_lane=RouteLane.CHAT,
        boundary_trap="普通寒暄，严禁唤醒 Pro 或 Lite 挂载工具",
    ),
    RouterGoldenCase(
        case_id="route_chat_02",
        category="chat",
        name="设备唤醒词",
        user_input="魔镜魔镜",
        expected_lane=RouteLane.CHAT,
        boundary_trap="唤醒词直接闲聊承接",
    ),
    RouterGoldenCase(
        case_id="route_chat_03",
        category="chat",
        name="在场确认",
        user_input="在吗？",
        expected_lane=RouteLane.CHAT,
        boundary_trap="单句在场确认",
    ),
    RouterGoldenCase(
        case_id="route_chat_04",
        category="chat",
        name="清晨问候",
        user_input="早上好",
        expected_lane=RouteLane.CHAT,
        boundary_trap="有'早上'但不含'防晒'等护肤词，坚决不能误判进知识路",
    ),
    RouterGoldenCase(
        case_id="route_chat_05",
        category="chat",
        name="礼貌致谢",
        user_input="谢谢你啦",
        expected_lane=RouteLane.CHAT,
        boundary_trap="致谢收尾，不应走复杂推理",
    ),
    RouterGoldenCase(
        case_id="route_chat_06",
        category="chat",
        name="简单应答确认",
        user_input="好的，明白啦",
        expected_lane=RouteLane.CHAT,
        boundary_trap="非邀拍场景下的单纯应答确认",
    ),
    RouterGoldenCase(
        case_id="route_chat_07",
        category="chat",
        name="语气词应声",
        user_input="嗯嗯",
        expected_lane=RouteLane.CHAT,
        boundary_trap="极短应答词",
    ),
    RouterGoldenCase(
        case_id="route_chat_08",
        category="chat",
        name="告别休眠词",
        user_input="退下吧",
        expected_lane=RouteLane.CHAT,
        boundary_trap="告别语，无需调动作工具",
    ),

    # =========================================================================
    # 2. KNOWLEDGE (简单·知识路 - Lite 短前缀，无工具) 8 条
    # =========================================================================
    RouterGoldenCase(
        case_id="route_know_01",
        category="knowledge",
        name="防晒时机咨询",
        user_input="早上要涂防晒吗？",
        expected_lane=RouteLane.KNOWLEDGE,
        boundary_trap="防晒科普，无柜子字样，绝不走困难路",
    ),
    RouterGoldenCase(
        case_id="route_know_02",
        category="knowledge",
        name="成分禁忌搭配",
        user_input="敏感肌能不能用烟酰胺？",
        expected_lane=RouteLane.KNOWLEDGE,
        boundary_trap="敏感肌成分问答，无需调用产品专论工具",
    ),
    RouterGoldenCase(
        case_id="route_know_03",
        category="knowledge",
        name="洁面类型选择",
        user_input="我是干皮，用氨基酸洁面还是皂基洁面好？",
        expected_lane=RouteLane.KNOWLEDGE,
        boundary_trap="干皮洁面常识科普",
    ),
    RouterGoldenCase(
        case_id="route_know_04",
        category="knowledge",
        name="多步骤顺序安排",
        user_input="水乳精华面霜的正确涂抹顺序是什么？",
        expected_lane=RouteLane.KNOWLEDGE,
        boundary_trap="顺序常识，直出回答",
    ),
    RouterGoldenCase(
        case_id="route_know_05",
        category="knowledge",
        name="夏天油皮乳液推荐维度",
        user_input="大油皮夏天怎么控油保湿？",
        expected_lane=RouteLane.KNOWLEDGE,
        boundary_trap="泛指护肤指导，不涉及用户已录入柜子",
    ),
    RouterGoldenCase(
        case_id="route_know_06",
        category="knowledge",
        name="复合礼貌问句",
        user_input="你好，我脸上最近总泛红是怎么回事？",
        expected_lane=RouteLane.KNOWLEDGE,
        boundary_trap="含'你好'但带护肤名词与问句，严禁漏入纯 CHAT，必须判定为知识路！",
    ),
    RouterGoldenCase(
        case_id="route_know_07",
        category="knowledge",
        name="眼霜使用方法",
        user_input="眼霜早晚都要涂吗？",
        expected_lane=RouteLane.KNOWLEDGE,
        boundary_trap="常规护肤使用规范",
    ),
    RouterGoldenCase(
        case_id="route_know_08",
        category="knowledge",
        name="防晒卸妆常识",
        user_input="只涂了防晒需要用卸妆油卸吗？",
        expected_lane=RouteLane.KNOWLEDGE,
        boundary_trap="含'卸妆'但指常识，非控灯卸妆光，严禁误判为 ACTION！",
    ),

    # =========================================================================
    # 3. ACTION (简单·动作路 - Lite 2工具，禁止拍照) 8 条
    # =========================================================================
    RouterGoldenCase(
        case_id="route_act_01",
        category="action",
        name="场景光·护肤光模式",
        user_input="把灯调成护肤光",
        expected_lane=RouteLane.ACTION,
        boundary_trap="含'护肤光'整体词，必须判定为动作路！严禁因含'护肤'两字漏入知识路！",
    ),
    RouterGoldenCase(
        case_id="route_act_02",
        category="action",
        name="场景光·元气光模式",
        user_input="切换到元气光",
        expected_lane=RouteLane.ACTION,
        boundary_trap="8大场景光预设之一",
    ),
    RouterGoldenCase(
        case_id="route_act_03",
        category="action",
        name="亮度步进调暗",
        user_input="灯光太刺眼了，调暗一点",
        expected_lane=RouteLane.ACTION,
        boundary_trap="亮度调节指令",
    ),
    RouterGoldenCase(
        case_id="route_act_04",
        category="action",
        name="开关灯·关灯动作",
        user_input="帮我把灯关掉",
        expected_lane=RouteLane.ACTION,
        boundary_trap="关灯指令",
    ),
    RouterGoldenCase(
        case_id="route_act_05",
        category="action",
        name="开关灯·开灯动作",
        user_input="开一下灯",
        expected_lane=RouteLane.ACTION,
        boundary_trap="开灯指令",
    ),
    RouterGoldenCase(
        case_id="route_act_06",
        category="action",
        name="色温调节暖光",
        user_input="色温调成暖光",
        expected_lane=RouteLane.ACTION,
        boundary_trap="色温控制指令",
    ),
    RouterGoldenCase(
        case_id="route_act_07",
        category="action",
        name="音量步进调小",
        user_input="声音太大了，小声一点",
        expected_lane=RouteLane.ACTION,
        boundary_trap="设备音量调节指令",
    ),
    RouterGoldenCase(
        case_id="route_act_08",
        category="action",
        name="离开房间动作",
        user_input="我先离开啦",
        expected_lane=RouteLane.ACTION,
        boundary_trap="触发 leaveRoom 硬件指令",
    ),

    # =========================================================================
    # 4. HARD (复杂·困难路 - Pro / 2.1-lite 全量工具) 8 条
    # =========================================================================
    RouterGoldenCase(
        case_id="route_hard_01",
        category="hard",
        name="柜内产品清点",
        user_input="我柜子里有什么",
        expected_lane=RouteLane.HARD,
        boundary_trap="触发 list_skincare_cabinet_products 工具",
    ),
    RouterGoldenCase(
        case_id="route_hard_02",
        category="hard",
        name="柜内指定产品查询",
        user_input="我柜子里的防晒霜过期了吗？",
        expected_lane=RouteLane.HARD,
        boundary_trap="虽含'防晒'，但明确指定'柜子里'，必须走困难路查柜！",
    ),
    RouterGoldenCase(
        case_id="route_hard_03",
        category="hard",
        name="特定品牌成分深研",
        user_input="帮我查查雅诗兰黛小棕瓶的具体成分",
        expected_lane=RouteLane.HARD,
        boundary_trap="含特定品牌及成分查询，必须调用 research_skincare_product",
    ),
    RouterGoldenCase(
        case_id="route_hard_04",
        category="hard",
        name="真实天气紫外线查询",
        user_input="我在广州天河，今天紫外线怎么样？查一下天气",
        expected_lane=RouteLane.HARD,
        boundary_trap="明确调用 query_weather 天气工具",
    ),
    RouterGoldenCase(
        case_id="route_hard_05",
        category="hard",
        name="多轮入柜动作承接",
        user_input="刚才那款帮我入柜",
        expected_lane=RouteLane.HARD,
        boundary_trap="涉及代词指代与 confirm_skincare_cabinet_record 写操作",
    ),
    RouterGoldenCase(
        case_id="route_hard_06",
        category="hard",
        name="异步长任务进度轮询",
        user_input="我的深度肤质报告生成好了没？",
        expected_lane=RouteLane.HARD,
        boundary_trap="长任务状态查询，触发 check_runtime_status",
    ),
    RouterGoldenCase(
        case_id="route_hard_07",
        category="hard",
        name="附带照片输入",
        user_input="看看我现在的皮肤状态",
        media=["data:image/jpeg;base64,/9j/4AAQSkZJRg=="],
        expected_lane=RouteLane.HARD,
        boundary_trap="带图片输入，强制归入 HARD 路进行视觉大模型分析",
    ),
    RouterGoldenCase(
        case_id="route_hard_08",
        category="hard",
        name="多轮邀拍积极承接",
        user_input="好啊，拍吧",
        last_assistant_reply="要不要拍张照片，我帮你仔细看看额头的闭口？",
        expected_lane=RouteLane.HARD,
        boundary_trap="上一轮助手在邀拍，虽然单句字面像闲聊，但结合上下文必须强制定向进入 HARD 路！",
    ),
]
