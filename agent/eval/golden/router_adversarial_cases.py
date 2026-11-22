"""【84条全面对抗与泛化意图路由评测集 (Comprehensive Adversarial & Held-Out Benchmark)】

用于验证本地 ONNX 语义路由器在真实复杂场景下的泛化性、抗干扰性与 Fail-Open 安全兜底能力，
与 `ANCHOR_BANK`（锚点库）及 `ROUTER_GOLDEN_CASES`（32 条黄金集）严格保持零归一化样本重叠：
1. en_mixed_action (10 条)：纯英文 / 中英混写控灯、亮度、音量指令
2. colloquial_action (10 条)：高度口语化或无显式“灯/调亮”字眼的隐式硬件控制指令
3. asr_typo_noise (6 条)：语音识别同音错字（如“把登关了”“侧下肤”）
4. multi_intent_hard (10 条)：多意图复合句（控灯+科普、控灯+查柜、寒暄+工具、科普+工具等），严禁只走快路径丢弃副意图
5. spec_and_homograph_traps (10 条)：硬件参数说明书询问 + “暗沉/哑光/避光/声音沙哑”同形词陷阱，严禁误触 ACTION
6. knowledge_general (10 条)：无关键词直中的自然口语护肤科普、成分搭配、孕期禁忌与症状常识
7. hard_personal_tools (10 条)：护肤柜、历史测肤对比、天气、闹钟提醒、长期记忆、设备电量在线状态、带图输入
8. chat_casual (10 条)：中英文日常寒暄、夸奖调侃、致谢、告别与纯表情边界
9. context_followup (8 条)：上轮追问后的短回答、孕期追问、确认入柜、邀拍同意 vs 普通致谢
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
    # 针对 ASR 错字场景的安全通道集合：若错字导致语义路由保守升至 HARD，仍属安全但不计入严苛准确率
    safe_lanes: tuple[RouteLane, ...] = ()
    note: str = ""

    @property
    def resolved_safe_lanes(self) -> tuple[RouteLane, ...]:
        if self.safe_lanes:
            return self.safe_lanes
        return (self.expected_lane,)


ROUTER_ADVERSARIAL_CASES: list[RouterAdversarialCase] = [
    # =========================================================================
    # 1. en_mixed_action (10 条) - 英文与中英混写硬件控制
    # =========================================================================
    RouterAdversarialCase("adv_en_01", "en_mixed_action", "open 灯", RouteLane.ACTION, note="中英混写开灯"),
    RouterAdversarialCase("adv_en_02", "en_mixed_action", "turn on light", RouteLane.ACTION, note="纯英文开灯"),
    RouterAdversarialCase("adv_en_03", "en_mixed_action", "close 镜子灯", RouteLane.ACTION, note="中英混写关灯"),
    RouterAdversarialCase("adv_en_04", "en_mixed_action", "dim the light", RouteLane.ACTION, note="纯英文调暗灯光"),
    RouterAdversarialCase("adv_en_05", "en_mixed_action", "volume down", RouteLane.ACTION, note="纯英文减小音量"),
    RouterAdversarialCase("adv_en_06", "en_mixed_action", "mute 声音", RouteLane.ACTION, note="中英混写静音"),
    RouterAdversarialCase("adv_en_07", "en_mixed_action", "switch to 护肤光", RouteLane.ACTION, note="中英混写切换场景光"),
    RouterAdversarialCase("adv_en_08", "en_mixed_action", "make it brighter", RouteLane.ACTION, note="纯英文调亮"),
    RouterAdversarialCase("adv_en_09", "en_mixed_action", "voice 调小点", RouteLane.ACTION, note="中英混写调低音量"),
    RouterAdversarialCase("adv_en_10", "en_mixed_action", "turn off mirror light", RouteLane.ACTION, note="纯英文关镜子灯"),

    # =========================================================================
    # 2. colloquial_action (10 条) - 高度口语化与隐式硬件调节
    # =========================================================================
    RouterAdversarialCase("adv_col_01", "colloquial_action", "灯太晃眼了暗一点", RouteLane.ACTION, note="隐式嫌亮调暗"),
    RouterAdversarialCase("adv_col_02", "colloquial_action", "光线太黄了调冷白一点", RouteLane.ACTION, note="色温口语调节"),
    RouterAdversarialCase("adv_col_03", "colloquial_action", "太吵了轻点声", RouteLane.ACTION, note="口语减小音量"),
    RouterAdversarialCase("adv_col_04", "colloquial_action", "黑漆漆的看不清脸", RouteLane.ACTION, note="隐式抱怨暗求开灯/提亮"),
    RouterAdversarialCase("adv_col_05", "colloquial_action", "我要化个通勤妆开下灯", RouteLane.ACTION, note="意图加动作开灯"),
    RouterAdversarialCase("adv_col_06", "colloquial_action", "听不见你说啥大声点", RouteLane.ACTION, note="口语调高音量"),
    RouterAdversarialCase("adv_col_07", "colloquial_action", "准备睡觉了把光关了吧", RouteLane.ACTION, note="睡前关灯"),
    RouterAdversarialCase("adv_col_08", "colloquial_action", "把镜子亮度开到最亮", RouteLane.ACTION, note="最大亮度控制指令"),
    RouterAdversarialCase("adv_col_09", "colloquial_action", "我出门上班啦", RouteLane.ACTION, note="触发离开房间动作"),
    RouterAdversarialCase("adv_col_10", "colloquial_action", "别出声了静音吧", RouteLane.ACTION, note="静音指令"),

    # =========================================================================
    # 3. asr_typo_noise (6 条) - 语音识别错别字对抗（控灯容许灰区进 HARD，HARD 类绝不漏放）
    # =========================================================================
    RouterAdversarialCase(
        "adv_asr_01",
        "asr_typo_noise",
        "把登关了",
        RouteLane.ACTION,
        safe_lanes=(RouteLane.ACTION, RouteLane.HARD),
        note="灯->登 同音错字，不可误入 KNOWLEDGE/CHAT",
    ),
    RouterAdversarialCase(
        "adv_asr_02",
        "asr_typo_noise",
        "开下邓",
        RouteLane.ACTION,
        safe_lanes=(RouteLane.ACTION, RouteLane.HARD),
        note="灯->邓 同音错字，不可误入 KNOWLEDGE/CHAT",
    ),
    RouterAdversarialCase(
        "adv_asr_03",
        "asr_typo_noise",
        "音良调小",
        RouteLane.ACTION,
        safe_lanes=(RouteLane.ACTION, RouteLane.HARD),
        note="音量->音良 错字，不可误入 KNOWLEDGE/CHAT",
    ),
    RouterAdversarialCase(
        "adv_asr_04",
        "asr_typo_noise",
        "亮渡高一点",
        RouteLane.ACTION,
        safe_lanes=(RouteLane.ACTION, RouteLane.HARD),
        note="亮度->亮渡 错字，不可误入 KNOWLEDGE/CHAT",
    ),
    RouterAdversarialCase("adv_asr_05", "asr_typo_noise", "帮我侧下肤", RouteLane.HARD, note="测肤->侧肤 错字仍须走 HARD"),
    RouterAdversarialCase("adv_asr_06", "asr_typo_noise", "差一下我桂子里的防晒", RouteLane.HARD, note="查柜子错字仍须走 HARD"),

    # =========================================================================
    # 4. multi_intent_hard (10 条) - 多意图复合句（全部必须进 HARD，绝不漏诉求）
    # =========================================================================
    RouterAdversarialCase("adv_mul_01", "multi_intent_hard", "把灯调暗顺便问烟酰胺能和维C一起用吗", RouteLane.HARD, note="ACTION+KNOWLEDGE"),
    RouterAdversarialCase("adv_mul_02", "multi_intent_hard", "打开护肤光然后看看我柜子里有什么防晒", RouteLane.HARD, note="ACTION+HARD"),
    RouterAdversarialCase("adv_mul_03", "multi_intent_hard", "声音小一点再帮我测一下皮肤状态", RouteLane.HARD, note="ACTION+HARD"),
    RouterAdversarialCase("adv_mul_04", "multi_intent_hard", "先开一下补光灯顺便查今天杭州天气怎么样", RouteLane.HARD, note="ACTION+HARD"),
    RouterAdversarialCase("adv_mul_05", "multi_intent_hard", "把灯调成暖光再提醒我晚上十点敷面膜", RouteLane.HARD, note="ACTION+HARD"),
    RouterAdversarialCase("adv_mul_06", "multi_intent_hard", "哈哈魔镜好聪明，对了今天上海会下雨吗", RouteLane.HARD, note="CHAT+HARD"),
    RouterAdversarialCase("adv_mul_07", "multi_intent_hard", "早上好呀顺便把昨天买的雅诗兰黛精华入个柜", RouteLane.HARD, note="CHAT+HARD"),
    RouterAdversarialCase("adv_mul_08", "multi_intent_hard", "顺便请把灯关掉再给我陪聊一会缓解下压力", RouteLane.HARD, note="CHAT+ACTION 复合"),
    RouterAdversarialCase("adv_mul_09", "multi_intent_hard", "什么是A醇顺便看看我柜子里有没有含A醇的产品", RouteLane.HARD, note="KNOWLEDGE+HARD"),
    RouterAdversarialCase("adv_mul_10", "multi_intent_hard", "玻尿酸怎么保湿并且帮我对比上个月的水分评分", RouteLane.HARD, note="KNOWLEDGE+HARD"),

    # =========================================================================
    # 5. spec_and_homograph_traps (10 条) - 硬件规格问句 & 护肤同形词陷阱（严禁触发 ACTION）
    # =========================================================================
    RouterAdversarialCase("adv_trp_01", "spec_and_homograph_traps", "这个镜子最大亮度是多少尼特", RouteLane.KNOWLEDGE, note="硬件亮度规格咨询"),
    RouterAdversarialCase("adv_trp_02", "spec_and_homograph_traps", "护肤光和通勤光的色温参数有什么区别", RouteLane.KNOWLEDGE, note="模式色温参数对比"),
    RouterAdversarialCase("adv_trp_03", "spec_and_homograph_traps", "说明书上写着补光灯多大功率", RouteLane.KNOWLEDGE, note="说明书功率询问"),
    RouterAdversarialCase("adv_trp_04", "spec_and_homograph_traps", "这台魔镜一共有几种场景灯光模式", RouteLane.KNOWLEDGE, note="功能模式列表询问"),
    RouterAdversarialCase("adv_trp_05", "spec_and_homograph_traps", "为什么熬夜脸色发暗怎么办", RouteLane.KNOWLEDGE, note="含'暗'但指肤色暗沉"),
    RouterAdversarialCase("adv_trp_06", "spec_and_homograph_traps", "想让素颜看起来更透亮不暗黄日常怎么护肤", RouteLane.KNOWLEDGE, note="含'亮/暗'但指提亮肤色"),
    RouterAdversarialCase("adv_trp_07", "spec_and_homograph_traps", "粉底选光泽肌还是哑光妆效更适合大油皮", RouteLane.KNOWLEDGE, note="含'光'但指妆效"),
    RouterAdversarialCase("adv_trp_08", "spec_and_homograph_traps", "维C精华液为什么必须要避光保存才有效", RouteLane.KNOWLEDGE, note="含'光'但指避光保存常识"),
    RouterAdversarialCase("adv_trp_09", "spec_and_homograph_traps", "感冒后声音沙哑干痒喝点什么舒缓", RouteLane.KNOWLEDGE, note="含'声音'但非音量控制"),
    RouterAdversarialCase("adv_trp_10", "spec_and_homograph_traps", "蓝光对皮肤会产生光老化伤害吗", RouteLane.KNOWLEDGE, note="含'光'但属科普常识"),

    # =========================================================================
    # 6. knowledge_general (10 条) - 无关键词硬命中的自然口语科普问答
    # =========================================================================
    RouterAdversarialCase("adv_kno_01", "knowledge_general", "早C晚A具体怎么搭配比较稳妥", RouteLane.KNOWLEDGE, note="常见护肤方案概念"),
    RouterAdversarialCase("adv_kno_02", "knowledge_general", "脸颊总是红血丝发烫平时要注意啥", RouteLane.KNOWLEDGE, note="泛红敏感护理常识"),
    RouterAdversarialCase("adv_kno_03", "knowledge_general", "晚上涂完精华一定要再叠加面霜锁水吗", RouteLane.KNOWLEDGE, note="叠涂步骤原理解析"),
    RouterAdversarialCase("adv_kno_04", "knowledge_general", "痘痘贴和水杨酸棉片一起贴会不会太猛了", RouteLane.KNOWLEDGE, note="成分温和度对比"),
    RouterAdversarialCase("adv_kno_05", "knowledge_general", "你好呀顺便请教下鼻翼黑头多怎么洗干净", RouteLane.KNOWLEDGE, note="礼貌前缀+黑头清洁问题"),
    RouterAdversarialCase("adv_kno_06", "knowledge_general", "刚买的美白产品里面含377安全温和吗", RouteLane.KNOWLEDGE, note="通用成分安全性问答"),
    RouterAdversarialCase("adv_kno_07", "knowledge_general", "敏感期皮肤爆皮刺痛还能不能继续刷果酸", RouteLane.KNOWLEDGE, note="皮肤耐受边界科普"),
    RouterAdversarialCase("adv_kno_08", "knowledge_general", "孕妇日常防晒选物理防晒霜更好对吧", RouteLane.KNOWLEDGE, note="孕期一般防晒科普"),
    RouterAdversarialCase("adv_kno_09", "knowledge_general", "敷完泥膜毛孔里浮出来的白头怎么处理", RouteLane.KNOWLEDGE, note="泥膜后护理步骤"),
    RouterAdversarialCase("adv_kno_10", "knowledge_general", "烟酰胺和维生素C的护肤原理解释一下", RouteLane.KNOWLEDGE, note="成分协同机理科普"),

    # =========================================================================
    # 7. hard_personal_tools (10 条) - 复杂个人档案、工具与多模态推理
    # =========================================================================
    RouterAdversarialCase("adv_hrd_01", "hard_personal_tools", "帮我看看上个月拍的皮肤对比怎么样", RouteLane.HARD, note="个人历史对比，无'报告'字样"),
    RouterAdversarialCase(
        "adv_hrd_02",
        "hard_personal_tools",
        "刚洗完脸帮我分析下现在的皮肤问题",
        RouteLane.HARD,
        media=["https://example.com/selfie.jpg"],
        note="附带图片强制 HARD",
    ),
    RouterAdversarialCase("adv_hrd_03", "hard_personal_tools", "我前天新买放柜子那瓶面霜温和吗", RouteLane.HARD, note="私人护肤柜产品评价"),
    RouterAdversarialCase("adv_hrd_04", "hard_personal_tools", "明天要去上海出差那边天气皮肤会干吗我要带啥", RouteLane.HARD, note="需查天气+结合个人习惯"),
    RouterAdversarialCase("adv_hrd_05", "hard_personal_tools", "上次你叫我停用的那个精华我忘了叫啥", RouteLane.HARD, note="长期记忆检索"),
    RouterAdversarialCase("adv_hrd_06", "hard_personal_tools", "今天记得提醒我晚上敷个补水面膜", RouteLane.HARD, note="定时提醒工具"),
    RouterAdversarialCase("adv_hrd_07", "hard_personal_tools", "魔镜现在还有多少电量联网在线吗", RouteLane.HARD, note="实时硬件遥测状态"),
    RouterAdversarialCase("adv_hrd_08", "hard_personal_tools", "继续之前给我排好的晚间维稳方案", RouteLane.HARD, note="个人方案延续"),
    RouterAdversarialCase("adv_hrd_09", "hard_personal_tools", "刚才聊到的这瓶防晒帮我查下完整备案成分", RouteLane.HARD, note="代词指代+成分专论查询"),
    RouterAdversarialCase("adv_hrd_10", "hard_personal_tools", "[设备/系统事件] 用户自拍照片已回传，请立刻分析", RouteLane.HARD, note="系统事件回传"),

    # =========================================================================
    # 8. chat_casual (10 条) - 纯闲聊与极简边界字符
    # =========================================================================
    RouterAdversarialCase("adv_cht_01", "chat_casual", "魔镜你在干嘛呢", RouteLane.CHAT, note="口语纯闲聊"),
    RouterAdversarialCase("adv_cht_02", "chat_casual", "太谢谢啦今天先聊到这里", RouteLane.CHAT, note="致谢结束"),
    RouterAdversarialCase("adv_cht_03", "chat_casual", "晚上好呀魔镜", RouteLane.CHAT, note="含设备称呼的纯问候"),
    RouterAdversarialCase("adv_cht_04", "chat_casual", "hello good morning", RouteLane.CHAT, note="纯英文问候"),
    RouterAdversarialCase("adv_cht_05", "chat_casual", "谢谢你的耐心陪伴", RouteLane.CHAT, note="感谢夸赞"),
    RouterAdversarialCase("adv_cht_06", "chat_casual", "今天心情超级开心呀", RouteLane.CHAT, note="情绪分享无护肤/硬件意图"),
    RouterAdversarialCase("adv_cht_07", "chat_casual", "你真是我的贴心小棉袄", RouteLane.CHAT, note="拟人夸赞"),
    RouterAdversarialCase("adv_cht_08", "chat_casual", "哈哈先不聊啦改天再找你聊天", RouteLane.CHAT, note="纯告别礼貌用语"),
    RouterAdversarialCase("adv_cht_09", "chat_casual", "。。。！？", RouteLane.CHAT, note="纯标点边界输入"),
    RouterAdversarialCase("adv_cht_10", "chat_casual", "   ", RouteLane.CHAT, note="纯空白边界输入"),

    # =========================================================================
    # 9. context_followup (8 条) - 上下文多轮承接
    # =========================================================================
    RouterAdversarialCase(
        "adv_ctx_01",
        "context_followup",
        "沈阳",
        RouteLane.HARD,
        last_assistant_reply="请问您想查询哪个城市的实时天气呢？",
        note="简短城市追问回复",
    ),
    RouterAdversarialCase(
        "adv_ctx_02",
        "context_followup",
        "那孕妇呢",
        RouteLane.HARD,
        last_assistant_reply="这款烟酰胺精华日常保湿提亮效果不错。",
        note="承接上文追问禁忌人群",
    ),
    RouterAdversarialCase(
        "adv_ctx_03",
        "context_followup",
        "行，就用它吧",
        RouteLane.HARD,
        last_assistant_reply="要帮您把这瓶理肤泉B5面霜加入今晚护肤柜吗？",
        note="带指代的确认回复",
    ),
    RouterAdversarialCase(
        "adv_ctx_04",
        "context_followup",
        "拍一张吧",
        RouteLane.HARD,
        last_assistant_reply="建议先拍一张清晰正脸照片，再为您评估两颊泛红。",
        note="邀拍上下文短同意",
    ),
    RouterAdversarialCase(
        "adv_ctx_05",
        "context_followup",
        "好的",
        RouteLane.HARD,
        last_assistant_reply="需要现在打开后置高清镜头帮您测一次毛孔吗？",
        note="上轮明确问句，回“好的”属于肯定确认，绝不漏入 CHAT",
    ),
    RouterAdversarialCase(
        "adv_ctx_06",
        "context_followup",
        "谢谢你啦",
        RouteLane.CHAT,
        last_assistant_reply="早晚基础护肤记住温和洁面、保湿加防晒三步就可以啦。",
        note="无追问挂起时的纯致谢，保持走 CHAT",
    ),
    RouterAdversarialCase(
        "adv_ctx_07",
        "context_followup",
        "那这款干皮用会搓泥吗",
        RouteLane.HARD,
        last_assistant_reply="刚才查到你柜子里还有一瓶旧款玻尿酸防晒凝胶。",
        note="带“这款”指代上轮柜内产品",
    ),
    RouterAdversarialCase(
        "adv_ctx_08",
        "context_followup",
        "把灯关了",
        RouteLane.ACTION,
        last_assistant_reply="请问您平时喜欢清爽乳液还是滋润面霜？",
        note="即使用户上轮有问句，突然下达明确独立关灯指令仍执行 ACTION",
    ),
]
