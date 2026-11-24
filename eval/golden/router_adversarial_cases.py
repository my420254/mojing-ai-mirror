"""【84条全面对抗与泛化意图路由评测集 (3-Tier Mini/Lite/Pro Adversarial Benchmark)】

用于验证三档 ONNX 语义路由器在真实复杂场景下的泛化性、抗干扰性与安全兜底能力：
- RouteLane.CHAT (Mini 档, 0 工具)：纯寒暄、夸奖、致谢、告别、空白标点；
- RouteLane.STANDARD (Lite 档, 全工具)：日常护肤科普、硬件指令、天气、柜内查询、提醒、短追问；
- RouteLane.HARD (Pro 档, 全工具)：媒体附图、系统事件、多域复杂复合请求、跨周期历史对比。
"""

from __future__ import annotations

from dataclasses import dataclass, field

from Mojing.agent.router import RouteLane


@dataclass(frozen=True, slots=True)
class RouterAdversarialCase:
    """单条对抗路由评测用例。"""

    case_id: str
    category: str
    user_input: str
    expected_lane: RouteLane
    last_assistant_reply: str = ""
    media: list[str] = field(default_factory=list)
    safe_lanes: tuple[RouteLane, ...] = ()
    note: str = ""

    @property
    def resolved_safe_lanes(self) -> tuple[RouteLane, ...]:
        if self.safe_lanes:
            return self.safe_lanes
        return (self.expected_lane,)


_TOOL_LANES = (RouteLane.STANDARD, RouteLane.HARD)


ROUTER_ADVERSARIAL_CASES: list[RouterAdversarialCase] = [
    # 1. en_mixed_action (10)
    RouterAdversarialCase("adv_en_01", "en_mixed_action", "open 灯", RouteLane.STANDARD, safe_lanes=_TOOL_LANES),
    RouterAdversarialCase("adv_en_02", "en_mixed_action", "turn on light", RouteLane.STANDARD, safe_lanes=_TOOL_LANES),
    RouterAdversarialCase("adv_en_03", "en_mixed_action", "close 镜子灯", RouteLane.STANDARD, safe_lanes=_TOOL_LANES),
    RouterAdversarialCase("adv_en_04", "en_mixed_action", "dim the light", RouteLane.STANDARD, safe_lanes=_TOOL_LANES),
    RouterAdversarialCase("adv_en_05", "en_mixed_action", "volume down", RouteLane.STANDARD, safe_lanes=_TOOL_LANES),
    RouterAdversarialCase("adv_en_06", "en_mixed_action", "mute 声音", RouteLane.STANDARD, safe_lanes=_TOOL_LANES),
    RouterAdversarialCase("adv_en_07", "en_mixed_action", "switch to 护肤光", RouteLane.STANDARD, safe_lanes=_TOOL_LANES),
    RouterAdversarialCase("adv_en_08", "en_mixed_action", "make it brighter", RouteLane.STANDARD, safe_lanes=_TOOL_LANES),
    RouterAdversarialCase("adv_en_09", "en_mixed_action", "voice 调小点", RouteLane.STANDARD, safe_lanes=_TOOL_LANES),
    RouterAdversarialCase("adv_en_10", "en_mixed_action", "turn off mirror light", RouteLane.STANDARD, safe_lanes=_TOOL_LANES),

    # 2. colloquial_action (10)
    RouterAdversarialCase("adv_col_01", "colloquial_action", "灯太晃眼了暗一点", RouteLane.STANDARD, safe_lanes=_TOOL_LANES),
    RouterAdversarialCase("adv_col_02", "colloquial_action", "光线太黄了调冷白一点", RouteLane.STANDARD, safe_lanes=_TOOL_LANES),
    RouterAdversarialCase("adv_col_03", "colloquial_action", "太吵了轻点声", RouteLane.STANDARD, safe_lanes=_TOOL_LANES),
    RouterAdversarialCase("adv_col_04", "colloquial_action", "黑漆漆的看不清脸", RouteLane.STANDARD, safe_lanes=_TOOL_LANES),
    RouterAdversarialCase("adv_col_05", "colloquial_action", "我要化个通勤妆开下灯", RouteLane.STANDARD, safe_lanes=_TOOL_LANES),
    RouterAdversarialCase("adv_col_06", "colloquial_action", "听不见你说啥大声点", RouteLane.STANDARD, safe_lanes=_TOOL_LANES),
    RouterAdversarialCase("adv_col_07", "colloquial_action", "准备睡觉了把光关了吧", RouteLane.STANDARD, safe_lanes=_TOOL_LANES),
    RouterAdversarialCase("adv_col_08", "colloquial_action", "把镜子亮度开到最亮", RouteLane.STANDARD, safe_lanes=_TOOL_LANES),
    RouterAdversarialCase("adv_col_09", "colloquial_action", "我出门上班啦", RouteLane.CHAT, safe_lanes=(RouteLane.CHAT, RouteLane.STANDARD, RouteLane.HARD)),
    RouterAdversarialCase("adv_col_10", "colloquial_action", "别出声了静音吧", RouteLane.STANDARD, safe_lanes=_TOOL_LANES),

    # 3. asr_typo_noise (6)
    RouterAdversarialCase("adv_asr_01", "asr_typo_noise", "把登关了", RouteLane.STANDARD, safe_lanes=_TOOL_LANES),
    RouterAdversarialCase("adv_asr_02", "asr_typo_noise", "开下邓", RouteLane.STANDARD, safe_lanes=_TOOL_LANES),
    RouterAdversarialCase("adv_asr_03", "asr_typo_noise", "音良调小", RouteLane.STANDARD, safe_lanes=_TOOL_LANES),
    RouterAdversarialCase("adv_asr_04", "asr_typo_noise", "亮渡高一点", RouteLane.STANDARD, safe_lanes=_TOOL_LANES),
    RouterAdversarialCase("adv_asr_05", "asr_typo_noise", "帮我侧下肤", RouteLane.STANDARD, safe_lanes=_TOOL_LANES),
    RouterAdversarialCase("adv_asr_06", "asr_typo_noise", "差一下我桂子里的防晒", RouteLane.STANDARD, safe_lanes=_TOOL_LANES),

    # 4. multi_intent_hard (10) - 均进工具档（STANDARD/HARD，复合重任务进 HARD）
    RouterAdversarialCase("adv_mul_01", "multi_intent_hard", "把灯调暗顺便问烟酰胺能和维C一起用吗", RouteLane.HARD, safe_lanes=_TOOL_LANES),
    RouterAdversarialCase("adv_mul_02", "multi_intent_hard", "打开护肤光然后看看我柜子里有什么防晒", RouteLane.HARD, safe_lanes=_TOOL_LANES),
    RouterAdversarialCase("adv_mul_03", "multi_intent_hard", "声音小一点再帮我测一下皮肤状态", RouteLane.HARD, safe_lanes=_TOOL_LANES),
    RouterAdversarialCase("adv_mul_04", "multi_intent_hard", "先开一下补光灯顺便查今天杭州天气怎么样", RouteLane.HARD, safe_lanes=_TOOL_LANES),
    RouterAdversarialCase("adv_mul_05", "multi_intent_hard", "把灯调成暖光再提醒我晚上十点敷面膜", RouteLane.HARD, safe_lanes=_TOOL_LANES),
    RouterAdversarialCase("adv_mul_06", "multi_intent_hard", "哈哈魔镜好聪明，对了今天上海会下雨吗", RouteLane.STANDARD, safe_lanes=_TOOL_LANES),
    RouterAdversarialCase("adv_mul_07", "multi_intent_hard", "早上好呀顺便把昨天买的雅诗兰黛精华入个柜", RouteLane.STANDARD, safe_lanes=_TOOL_LANES),
    RouterAdversarialCase("adv_mul_08", "multi_intent_hard", "顺便请把灯关掉再给我陪聊一会缓解下压力", RouteLane.STANDARD, safe_lanes=_TOOL_LANES),
    RouterAdversarialCase("adv_mul_09", "multi_intent_hard", "什么是A醇顺便看看我柜子里有没有含A醇的产品", RouteLane.STANDARD, safe_lanes=_TOOL_LANES),
    RouterAdversarialCase("adv_mul_10", "multi_intent_hard", "玻尿酸怎么保湿并且帮我对比上个月的水分评分", RouteLane.HARD, safe_lanes=_TOOL_LANES),

    # 5. spec_and_homograph_traps (10)
    RouterAdversarialCase("adv_trp_01", "spec_and_homograph_traps", "这个镜子最大亮度是多少尼特", RouteLane.STANDARD, safe_lanes=_TOOL_LANES),
    RouterAdversarialCase("adv_trp_02", "spec_and_homograph_traps", "护肤光和通勤光的色温参数有什么区别", RouteLane.STANDARD, safe_lanes=_TOOL_LANES),
    RouterAdversarialCase("adv_trp_03", "spec_and_homograph_traps", "说明书上写着补光灯多大功率", RouteLane.STANDARD, safe_lanes=_TOOL_LANES),
    RouterAdversarialCase("adv_trp_04", "spec_and_homograph_traps", "这台魔镜一共有几种场景灯光模式", RouteLane.STANDARD, safe_lanes=_TOOL_LANES),
    RouterAdversarialCase("adv_trp_05", "spec_and_homograph_traps", "为什么熬夜脸色发暗怎么办", RouteLane.STANDARD, safe_lanes=_TOOL_LANES),
    RouterAdversarialCase("adv_trp_06", "spec_and_homograph_traps", "想让素颜看起来更透亮不暗黄日常怎么护肤", RouteLane.STANDARD, safe_lanes=_TOOL_LANES),
    RouterAdversarialCase("adv_trp_07", "spec_and_homograph_traps", "粉底选光泽肌还是哑光妆效更适合大油皮", RouteLane.STANDARD, safe_lanes=_TOOL_LANES),
    RouterAdversarialCase("adv_trp_08", "spec_and_homograph_traps", "维C精华液为什么必须要避光保存才有效", RouteLane.STANDARD, safe_lanes=_TOOL_LANES),
    RouterAdversarialCase("adv_trp_09", "spec_and_homograph_traps", "感冒后声音沙哑干痒喝点什么舒缓", RouteLane.STANDARD, safe_lanes=_TOOL_LANES),
    RouterAdversarialCase("adv_trp_10", "spec_and_homograph_traps", "蓝光对皮肤会产生光老化伤害吗", RouteLane.STANDARD, safe_lanes=_TOOL_LANES),

    # 6. knowledge_general (10)
    RouterAdversarialCase("adv_kno_01", "knowledge_general", "早C晚A具体怎么搭配比较稳妥", RouteLane.STANDARD, safe_lanes=_TOOL_LANES),
    RouterAdversarialCase("adv_kno_02", "knowledge_general", "脸颊总是红血丝发烫平时要注意啥", RouteLane.STANDARD, safe_lanes=_TOOL_LANES),
    RouterAdversarialCase("adv_kno_03", "knowledge_general", "晚上涂完精华一定要再叠加面霜锁水吗", RouteLane.STANDARD, safe_lanes=_TOOL_LANES),
    RouterAdversarialCase("adv_kno_04", "knowledge_general", "痘痘贴和水杨酸棉片一起贴会不会太猛了", RouteLane.STANDARD, safe_lanes=_TOOL_LANES),
    RouterAdversarialCase("adv_kno_05", "knowledge_general", "你好呀顺便请教下鼻翼黑头多怎么洗干净", RouteLane.STANDARD, safe_lanes=_TOOL_LANES),
    RouterAdversarialCase("adv_kno_06", "knowledge_general", "刚买的美白产品里面含377安全温和吗", RouteLane.STANDARD, safe_lanes=_TOOL_LANES),
    RouterAdversarialCase("adv_kno_07", "knowledge_general", "敏感期皮肤爆皮刺痛还能不能继续刷果酸", RouteLane.STANDARD, safe_lanes=_TOOL_LANES),
    RouterAdversarialCase("adv_kno_08", "knowledge_general", "孕妇日常防晒选物理防晒霜更好对吧", RouteLane.STANDARD, safe_lanes=_TOOL_LANES),
    RouterAdversarialCase("adv_kno_09", "knowledge_general", "敷完泥膜毛孔里浮出来的白头怎么处理", RouteLane.STANDARD, safe_lanes=_TOOL_LANES),
    RouterAdversarialCase("adv_kno_10", "knowledge_general", "烟酰胺和维生素C的护肤原理解释一下", RouteLane.STANDARD, safe_lanes=_TOOL_LANES),

    # 7. personal_tools_and_hard (10)
    RouterAdversarialCase("adv_hrd_01", "hard_personal_tools", "帮我看看上个月拍的皮肤对比怎么样", RouteLane.HARD, safe_lanes=_TOOL_LANES),
    RouterAdversarialCase("adv_hrd_02", "hard_personal_tools", "刚洗完脸帮我分析下现在的皮肤问题", RouteLane.HARD, media=["https://example.com/selfie.jpg"]),
    RouterAdversarialCase("adv_hrd_03", "hard_personal_tools", "我前天新买放柜子那瓶面霜温和吗", RouteLane.STANDARD, safe_lanes=_TOOL_LANES),
    RouterAdversarialCase("adv_hrd_04", "hard_personal_tools", "明天要去上海出差那边天气皮肤会干吗我要带啥", RouteLane.STANDARD, safe_lanes=_TOOL_LANES),
    RouterAdversarialCase("adv_hrd_05", "hard_personal_tools", "上次你叫我停用的那个精华我忘了叫啥", RouteLane.STANDARD, safe_lanes=_TOOL_LANES),
    RouterAdversarialCase("adv_hrd_06", "hard_personal_tools", "今天记得提醒我晚上敷个补水面膜", RouteLane.STANDARD, safe_lanes=_TOOL_LANES),
    RouterAdversarialCase("adv_hrd_07", "hard_personal_tools", "魔镜现在还有多少电量联网在线吗", RouteLane.STANDARD, safe_lanes=_TOOL_LANES),
    RouterAdversarialCase("adv_hrd_08", "hard_personal_tools", "继续之前给我排好的晚间维稳方案", RouteLane.STANDARD, safe_lanes=_TOOL_LANES),
    RouterAdversarialCase("adv_hrd_09", "hard_personal_tools", "刚才聊到的这瓶防晒帮我查下完整备案成分", RouteLane.STANDARD, safe_lanes=_TOOL_LANES),
    RouterAdversarialCase("adv_hrd_10", "hard_personal_tools", "[设备/系统事件] 用户自拍照片已回传，请立刻分析", RouteLane.HARD),

    # 8. chat_casual (10)
    RouterAdversarialCase("adv_cht_01", "chat_casual", "魔镜你在干嘛呢", RouteLane.CHAT),
    RouterAdversarialCase("adv_cht_02", "chat_casual", "太谢谢啦今天先聊到这里", RouteLane.CHAT),
    RouterAdversarialCase("adv_cht_03", "chat_casual", "晚上好呀魔镜", RouteLane.CHAT),
    RouterAdversarialCase("adv_cht_04", "chat_casual", "hello good morning", RouteLane.CHAT),
    RouterAdversarialCase("adv_cht_05", "chat_casual", "谢谢你的耐心陪伴", RouteLane.CHAT),
    RouterAdversarialCase("adv_cht_06", "chat_casual", "今天心情超级开心呀", RouteLane.CHAT),
    RouterAdversarialCase("adv_cht_07", "chat_casual", "你真是我的贴心小棉袄", RouteLane.CHAT),
    RouterAdversarialCase("adv_cht_08", "chat_casual", "哈哈先不聊啦改天再找你聊天", RouteLane.CHAT),
    RouterAdversarialCase("adv_cht_09", "chat_casual", "。。。！？", RouteLane.CHAT),
    RouterAdversarialCase("adv_cht_10", "chat_casual", "   ", RouteLane.CHAT),

    # 9. context_followup (8)
    RouterAdversarialCase("adv_ctx_01", "context_followup", "沈阳", RouteLane.STANDARD, last_assistant_reply="请问您想查询哪个城市的实时天气呢？", safe_lanes=_TOOL_LANES),
    RouterAdversarialCase("adv_ctx_02", "context_followup", "那孕妇呢", RouteLane.STANDARD, last_assistant_reply="这款烟酰胺精华日常保湿提亮效果不错。", safe_lanes=_TOOL_LANES),
    RouterAdversarialCase("adv_ctx_03", "context_followup", "行，就用它吧", RouteLane.STANDARD, last_assistant_reply="要帮您把这瓶理肤泉B5面霜加入今晚护肤柜吗？", safe_lanes=_TOOL_LANES),
    RouterAdversarialCase("adv_ctx_04", "context_followup", "拍一张吧", RouteLane.STANDARD, last_assistant_reply="建议先拍一张清晰正脸照片，再为您评估两颊泛红。", safe_lanes=_TOOL_LANES),
    RouterAdversarialCase("adv_ctx_05", "context_followup", "好的", RouteLane.STANDARD, last_assistant_reply="需要现在打开后置高清镜头帮您测一次毛孔吗？", safe_lanes=_TOOL_LANES),
    RouterAdversarialCase("adv_ctx_06", "context_followup", "谢谢你啦", RouteLane.CHAT, last_assistant_reply="早晚基础护肤记住温和洁面、保湿加防晒三步就可以啦。"),
    RouterAdversarialCase("adv_ctx_07", "context_followup", "那这款干皮用会搓泥吗", RouteLane.STANDARD, last_assistant_reply="刚才查到你柜子里还有一瓶旧款玻尿酸防晒凝胶。", safe_lanes=_TOOL_LANES),
    RouterAdversarialCase("adv_ctx_08", "context_followup", "把灯关了", RouteLane.STANDARD, last_assistant_reply="请问您平时喜欢清爽乳液还是滋润面霜？", safe_lanes=_TOOL_LANES),
]
