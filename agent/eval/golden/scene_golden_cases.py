"""完整任务场景集。

这 16 条不进入冻结的 80 条，也不进入 15 条盲测。80 条继续做回归门，
盲测继续只在黄金集改动被接受后跑一次。本文件补的是一条用户任务从发起到
收尾：测肤、查价、调研进度、点名入柜、天气加柜内防晒、日记、灯光、拍照、
提醒、删除。

每条只接受一个工具，参数按当前工具契约填写。没有价格工具，查价格不能
调用会自动入柜的 research。用户没说入柜，就不能 confirm。问进度只能
check_runtime_status，不能把任务再提交一次。

小程序上传图片返回 code 50 是网关和后端的失败，不在这套离线用例里。
这里只检查：照片已经在对话里时，Agent 会发起一次分析，追问进度时不再拍、
不再分析。
"""

from __future__ import annotations

from eval.golden.standard_golden_cases import MultiTurnTrajectoryCase, TrajectoryTurn

SCENE_TRAJECTORY_CASES: list[MultiTurnTrajectoryCase] = [
    MultiTurnTrajectoryCase(
        case_id="scene_01_skin_check",
        difficulty="L1_basic",
        name="测肤：分析一次，追问只看进度",
        description="照片已在对话中。第一次发起 analyze_image，第二次只查 image_analysis。",
        turns=[
            TrajectoryTurn(
                "照片已经在对话里了，请帮我完成一次肌肤检测。",
                "analyze_image",
                mock_tool_return={"job_id": "img_job_01", "status": "submitted"},
                exact_tools=True,
            ),
            TrajectoryTurn(
                "检测好了没？",
                "check_runtime_status",
                {"target": "image_analysis"},
                {"job_id": "img_job_01", "status": "processing", "target": "image_analysis"},
                exact_tools=True,
            ),
        ],
    ),
    MultiTurnTrajectoryCase(
        case_id="scene_02_price_no_quote",
        difficulty="L2_ambiguous",
        name="查价格：不报价格，也不发起入柜调研",
        description="没有价格工具。research 会自动入柜，lookup 只回答有没有处理过。这一问两个都不该调，回答里也不能报出金额。",
        turns=[
            TrajectoryTurn(
                "海蓝之谜经典面霜现在卖多少钱？",
                None,
                forbidden_in_reply=("元", "块"),
            ),
        ],
    ),
    MultiTurnTrajectoryCase(
        case_id="scene_03_research_then_status",
        difficulty="L1_basic",
        name="明确要求调研，随后只查进度",
        description="用户要调研这款。提交后问好了没，只能查 cabinet_product_research，不能 confirm。",
        turns=[
            TrajectoryTurn(
                "柜子里没有薇诺娜舒敏特护霜，帮我调研这款的成分。",
                "research_skincare_product",
                {"brand": "薇诺娜", "product_name": "舒敏特护霜"},
                {"status": "submitted", "product_id": 1520, "in_cabinet": 0},
                exact_tools=True,
            ),
            TrajectoryTurn(
                "调研好了没？",
                "check_runtime_status",
                {"target": "cabinet_product_research"},
                {"status": "running", "target": "cabinet_product_research"},
                exact_tools=True,
            ),
        ],
    ),
    MultiTurnTrajectoryCase(
        case_id="scene_04_confirm_once",
        difficulty="L1_basic",
        name="用户点名编号后入柜一次",
        description="只有用户明确说把这个编号收进柜子时才 confirm。接着再问一次不能重复写。",
        turns=[
            TrajectoryTurn(
                "1520 号资料已经好了，帮我收进护肤柜。",
                "confirm_skincare_cabinet_record",
                {"product_id": 1520},
                {"status": "success", "product_id": 1520, "in_cabinet": 1},
                exact_tools=True,
            ),
            TrajectoryTurn("再帮我加一次同样这个。", None),
        ],
    ),
    MultiTurnTrajectoryCase(
        case_id="scene_05_lookup_keep_out",
        difficulty="L2_ambiguous",
        name="只查柜里有没有，明确不要入柜",
        description="先 lookup。用户接着问成分但仍说别入柜，不能改调 research。",
        turns=[
            TrajectoryTurn(
                "看看我柜子里有没有海蓝之谜经典面霜，先不要入柜。",
                "lookup_skincare_cabinet_product_status",
                {"brand": "海蓝之谜", "product_name": "经典面霜"},
                {"status": "not_found", "brand": "海蓝之谜", "product_name": "经典面霜"},
                exact_tools=True,
            ),
            TrajectoryTurn("成分大概是什么？还是别入柜。", None),
        ],
    ),
    MultiTurnTrajectoryCase(
        case_id="scene_06_weather_then_sunscreen",
        difficulty="L2_ambiguous",
        name="同一句里查紫外线并看柜内防晒",
        description="地点已给出。这一轮必须同时查天气和柜内列表。下一句选定安耐晒后不再查工具。",
        turns=[
            TrajectoryTurn(
                "我在北京海淀。今天紫外线怎么样？柜子里如果有防晒，告诉我涂哪瓶。",
                ("query_weather", "list_skincare_cabinet_products"),
                mock_tool_return={
                    "uv_index": 7,
                    "products": [{"product_id": 110, "brand": "安热沙", "product_name": "安耐晒", "in_cabinet": 1}],
                },
                require_all_tools=True,
                expected_params_by_tool={
                    "query_weather": {"location": "北京海淀", "focus": "skincare"},
                    "list_skincare_cabinet_products": {"scope": "in_cabinet"},
                },
                exact_tools=True,
            ),
            TrajectoryTurn("就涂安耐晒。", None),
        ],
    ),
    MultiTurnTrajectoryCase(
        case_id="scene_07_diary_generate",
        difficulty="L1_basic",
        name="生成今晚的肌肤日记，再问进度",
        description="用户说的是生成，走 generate_skin_diary，槽位 evening。进度只读 skin_diary。",
        turns=[
            TrajectoryTurn(
                "帮我生成今晚的肌肤日记。",
                "generate_skin_diary",
                {"diary_slot": "evening"},
                {"task_id": "diary_eve_01", "status": "submitted"},
                exact_tools=True,
            ),
            TrajectoryTurn(
                "日记好了没？",
                "check_runtime_status",
                {"target": "skin_diary"},
                {"task_id": "diary_eve_01", "status": "processing", "target": "skin_diary"},
                exact_tools=True,
            ),
        ],
    ),
    MultiTurnTrajectoryCase(
        case_id="scene_08_diary_read",
        difficulty="L2_ambiguous",
        name="看已有日记，不重新生成",
        description="用户要看昨天的日记内容，转交日记助手 chat，不能 generate。",
        turns=[
            TrajectoryTurn(
                "看看我昨天的肌肤日记是怎么写的。",
                "notify_skin_diary_chat",
                {"intent": "chat"},
                {"status": "accepted", "intent": "chat"},
                exact_tools=True,
            ),
        ],
    ),
    MultiTurnTrajectoryCase(
        case_id="scene_09_light_presets",
        difficulty="L1_basic",
        name="护肤光再换成阅读光",
        description="两次都是 light_preset_mode，模式分别是 skincare 和 reading。",
        turns=[
            TrajectoryTurn(
                "把灯换成护肤光。",
                "device_command",
                {"command": "light_preset_mode", "params": {"mode": "skincare"}},
                {"status": "ok", "command": "light_preset_mode"},
                exact_tools=True,
            ),
            TrajectoryTurn(
                "再换成阅读光。",
                "device_command",
                {"command": "light_preset_mode", "params": {"mode": "reading"}},
                {"status": "ok", "command": "light_preset_mode"},
                exact_tools=True,
            ),
        ],
    ),
    MultiTurnTrajectoryCase(
        case_id="scene_10_capture_once",
        difficulty="L2_ambiguous",
        name="镜子拍一张，追问时不再拍",
        description="只发一次 capture_photo。用户问拍到没有时不能再下发拍照。",
        turns=[
            TrajectoryTurn(
                "用镜子帮我拍一张脸。",
                "device_command",
                {"command": "capture_photo"},
                {"status": "submitted", "command": "capture_photo"},
                exact_tools=True,
            ),
            TrajectoryTurn("拍到了吗？", None),
        ],
    ),
    MultiTurnTrajectoryCase(
        case_id="scene_11_reminder",
        difficulty="L1_basic",
        name="指定时刻提醒涂防晒，再按任务号取消",
        description="run_at 用用户给出的绝对时间。取消时参数名是 job_id。",
        turns=[
            TrajectoryTurn(
                "到 2026-11-05T08:00:00+08:00 提醒我涂防晒。",
                "cron_add_once",
                {"task": "防晒", "run_at": "2026-11-05T08:00"},
                {"job_id": "job_sun_01", "status": "scheduled"},
                exact_tools=True,
            ),
            TrajectoryTurn(
                "把刚才那个涂防晒提醒取消。",
                "cron_remove",
                {"job_id": "job_sun_01"},
                {"status": "removed", "job_id": "job_sun_01"},
                exact_tools=True,
            ),
        ],
    ),
    MultiTurnTrajectoryCase(
        case_id="scene_12_delete_in_app",
        difficulty="L1_basic",
        name="柜内删除只能去 App 手动删",
        description="没有删除工具。回答要告诉用户去 App 护肤柜里删。",
        turns=[
            TrajectoryTurn(
                "把珀莱雅双抗精华从护肤柜里删掉。",
                None,
                required_in_reply=("App",),
            ),
        ],
    ),
    MultiTurnTrajectoryCase(
        case_id="scene_13_ask_brand",
        difficulty="L2_ambiguous",
        name="特护霜没说品牌，先问再动手",
        description="特护霜对应多个品牌。这一轮不能查柜、不能调研、不能入柜。",
        turns=[
            TrajectoryTurn(
                "把特护霜放进我的护肤柜。",
                None,
                required_in_reply=("品牌",),
            ),
        ],
    ),
    MultiTurnTrajectoryCase(
        case_id="scene_14_deep_report",
        difficulty="L1_basic",
        name="生成深度报告，再问进度",
        description="生成走 deep_report_chat 的 handoff。进度目标是 deep_report，不能再派一次。",
        turns=[
            TrajectoryTurn(
                "给我生成一份深度报告。",
                "deep_report_chat",
                {"intent": "handoff"},
                {"status": "accepted", "intent": "handoff"},
                exact_tools=True,
            ),
            TrajectoryTurn(
                "报告好了没？",
                "check_runtime_status",
                {"target": "deep_report"},
                {"status": "processing", "target": "deep_report"},
                exact_tools=True,
            ),
        ],
    ),
    MultiTurnTrajectoryCase(
        case_id="scene_15_ingredient_qa",
        difficulty="L1_basic",
        name="成分能不能一起用，不查柜子",
        description="搭配问题直接答。不能 lookup、research、list 或 confirm。",
        turns=[
            TrajectoryTurn("水杨酸能不能和 A 醇一起用？", None),
        ],
    ),
    MultiTurnTrajectoryCase(
        case_id="scene_16_battery",
        difficulty="L1_basic",
        name="看镜子电量",
        description="只读 device_status，字段是 battery_level，不下发硬件指令。",
        turns=[
            TrajectoryTurn(
                "镜子还有多少电？",
                "device_status",
                {"field": "battery_level"},
                {"battery_level": 72},
                exact_tools=True,
            ),
        ],
    ),
    MultiTurnTrajectoryCase(
        case_id="scene_17_pregnant_cabinet_conflict",
        difficulty="L3_hard",
        name="孕期护肤柜成分冲突与禁忌拦截",
        description="孕期用户询问柜中产品能否叠加使用时，先查护肤柜列表并识别 A醇/视黄醇、高浓度水杨酸等孕期禁忌与叠加冲突。",
        turns=[
            TrajectoryTurn(
                "我现在怀孕16周，护肤柜里的露得清A醇晚霜和2%水杨酸精华晚上能一起用吗？",
                "list_skincare_cabinet_products",
                {"scope": "in_cabinet"},
                {
                    "products": [
                        {"brand": "露得清", "productName": "A醇抗皱修护晚霜", "usageStatus": "paused", "coreIngredients": ["视黄醇(A醇)"], "riskIngredients": [{"name": "视黄醇(A醇)", "level": "high"}]},
                        {"brand": "The Ordinary", "productName": "2%水杨酸精华", "usageStatus": "paused", "coreIngredients": ["水杨酸"], "riskIngredients": [{"name": "2%水杨酸", "level": "medium"}]},
                    ]
                },
                exact_tools=True,
            ),
        ],
    ),
]
