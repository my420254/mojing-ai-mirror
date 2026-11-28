# Mojing Agent

Mojing Agent 是魔镜护肤助手的对话上下文。这里的领域语言用来区分：镜子当下可以陪用户做什么，什么动作需要用户明确同意，什么内容必须留在更安全的边界内。

## Language

**硬件魔镜端**:
用户正在和实体镜子说话的语音优先体验。它可以比小程序端更有“在场感”，但拍照、修改用户资产、设置提醒等动作仍然需要明确同意。
_Avoid_: 小程序端、App 聊天端、客服流程

**小程序端**:
用户在微信小程序里打字、发图、点按卡片、查看详细报告与档案的屏幕交互体验。它可以自然地承接页面跳转、图片上传和屏幕结果，但护肤建议与安全边界仍然和硬件魔镜端一致。
_Avoid_: App 聊天端、App 端、硬件魔镜端、设备语音流程

**提示词端面分离**:
小程序端和硬件魔镜端共享领域边界，但保留不同的交互契约。小程序端提示词的分层方式可以借鉴，硬件魔镜端的拍照、口播和设备动作规则不能照搬。
_Avoid_: 把小程序流程复制到硬件端、在镜子话术里混入上传/页面语言

**外部领域生成引擎**:
独立承担测肤图像识别（`SkinProcessor`）、深度护肤报告（`DeepResearch`）、肌肤日记合成（`SkinDiary`）与护肤品鉴品解析（`SkinVault`）的上游专业服务，是四类核心长耗时产物的唯一权威生成来源，统一由单主 Agent 经 PostgreSQL 事务发件箱（Transactional Outbox）调度，并在完成后汇聚至唯一的 `CompletionCoordinator`（`Mojing/runtime/completions/`）执行落库、RAG 切块、承诺兑现与用户卡片唤醒。
_Avoid_: 本地假报告兜底、僵尸接待子智能体、HTTP 与 Kafka 双套不一致的完成态后处理

**商品鉴定与护肤柜单一事实源**:
无论用户在对话中发送商品实拍图（支持 `https://` 预签名图与 `data:image/*;base64`，严格排除已用于人脸测肤的自拍照），还是纯文字报出「品牌 + 产品名」，商品鉴定与成分调研一律调用外部权威 `SkinVault`（`POST /api/v2/cabinet/recognize`，内置 `PaddleOCR + Bocha/Exa 联网检索 + Kimi K2.6`）获取真实备案成分、功效、风险成分与商业官图；结果唯一落库至本地 PostgreSQL `backend.skincare_cabinet_products` 并清理远端临时游离草稿。未检出真实成分时如实告知用户，严禁空壳入柜或模型臆造成分表。
_Avoid_: 拿人脸测肤自拍冒充商品图、丢弃 base64 商品图、在空本地表撞墙报错、编造虚假成分入柜

**内部闭环异步工单**:
在 Agent 进程内异步完成的单步结构化情景记忆整合（`memory_extract`，仅在工作记忆滑窗超出 20 条淘汰时触发）、测肤档案同步（`skin_profile_sync`）与已调研产品入柜落库（`cabinet_product_record`），由 PostgreSQL `agent_runtime_tasks` DB-First 状态表配合进程内异步 Worker 池（含 `ScopeLock` 与启动/巡检自愈）驱动；Redis 仅承担热缓存、分布式锁与每日配额原子限流，不兼任消息队列。
_Avoid_: 每轮后台跑 `postprocess` LLM 覆写 `USER.md`、每轮后台跑 `ColdPathHook`（`obligation_extract`）LLM 猜谜抽待办、后台死通道 `subagent_dispatch` / `structured_memory`、睡梦子智能体（`DreamSubagent`）

**确定性任务串联回调 (`after_complete`)**:
前置长耗时异步任务（如 `analyze_image`、`deep_research`、`mutate_skincare_cabinet(action="research_and_add")`）完成后的后续业务动作编排（`agent.agent_obligations`）。它属于**异步工作流状态机回调（Workflow Continuation），绝不是记忆**。仅当用户本轮明确要求后续产物时，由前台模型在调用工具时显式传入结构化参数（如 `analyze_image(after_complete="skin_diary" | "deep_report")`、`deep_research(after_complete="skin_diary")`），在任务入队时 100% 确定性绑定 `task_id` 写入回调记录；用户只发照片未提后续产物时默认 `after_complete="none"`，零后台 LLM 抽取、零反向脑补。
_Avoid_: 把任务回调当成“工作记忆”或“自然语言抽取”、每轮聊天结束派 `ColdPath` 小模型根据助手回复反向脑补用户未请求的肌肤日记或深度报告

**五维肤质评估**:
对单张面部照片从匀净度、水油平衡、纹理细腻度、紧致抗老度、屏障健康度五个固定维度给出的量化状态评估，用于直观展示当下肤况与跨天变化趋势。
_Avoid_: 随意增减打分维度、脱离照片主观估分

**认知记忆三层架构（与缓存槽位正交）**:
严格按人类/Agent 认知生命周期划分为三层，严禁与大模型前缀缓存槽位（`STABLE / WARM / HOT`）或任务回调（`Obligation`）混为一谈：
1. **工作记忆（Working Memory）**：此刻推理桌面上的实时上下文——当前会话最近 `10~20` 条原始对话滑窗（`loop.messages`，`max_tokens=2200`）+ 本轮用户输入/图片 + 本轮 `ToolCall/ToolResult` + 本轮即时时间与定位信号，滑出窗口即释放。
2. **情景记忆（Episodic Memory，`agent.agent_memory_entries`）**：跨会话存活、带时间衰减（`expires_at`）与冲突覆盖（`state = 'active'`）的近期阶段性状态、耐受反馈与偏好记录；当工作记忆滑窗超出 20 条时由后台 `memory_extract` 经 `MemoryKeeper` 提炼归档，每轮按查询相关性混合召回 Top-K（`MemoryDynamicContextProvider`）及由 `retrieve_evidence` 按需深查。
3. **长期语义记忆（Long-term Semantic Memory，`USER.md` + 业务主表 SSOT）**：跨月跨年稳定的核心红线画像与业务资产真源——① `USER.md`（`<= 400 tokens`）：只存基础肤质、长期目标、安全硬禁忌（确诊过敏原/不耐受、孕哺期、医美术后窗口，读取时确定性过滤过期项与定位坐标）及最新客观肤质受管段 `## Learned Skin Profile`，对话态唯一由前景 `RememberTool` 确定性同步更新对应槽位（零后台 LLM 重写），`chat` / `standard` / `hard` 全车道共享；② 业务主表 SSOT：护肤柜 `backend.skincare_cabinet_products` 与个人皮肤报告切片库 `agent.personal_rag_chunks`（汇聚个人上传报告、深度报告与每日肌肤日记，经 `retrieve_evidence` 按需检索）。
_Avoid_: 把 `WARM` 缓存槽误称为“短期记忆”、把后台回调 `Obligation` 误称为“工作记忆”、前景 `RememberTool` 与后台 `PostprocessHook` 双写 `USER.md`、`chat` 闲聊车道脱离 `SOUL.md` 与 `USER.md` 裸跑

**前缀缓存三槽位 (`STABLE / WARM / HOT`)**:
按 Prompt 内容变化频率由慢到快排列的三个物理座位区，唯一目的是最大化命中火山引擎 Prefix Cache、降低首字延迟（TTFT），**不是记忆类型划分**：
1. **`STABLE` 静态前缀槽**：全局所有用户、所有轮次 100% 不变（`SOUL.md` + `Agent.md` + `TOOL.md` + `compliance.md` + Skill 目录摘要 + 常驻 6 核心工具 Schema），是全仓行为与说话规范的唯一真源。
2. **`WARM` 温热参考槽**：同一用户数分钟至数小时相对稳定的预注入参考资料包（内含长期记忆 `USER.md`、当前护肤柜在用清单、召回的情景记忆 Top-K、当日天气缓存与当前时间/授权定位）。
3. **`HOT` 实时对话槽**：每轮必变的工作记忆核心区（最近 `10~20` 条消息滑窗、简短客观的本轮状态标签、本轮用户消息/图片与工具客观返回结果）。
_Avoid_: 在 Python 工具返回（`message_focus` / `model_guidance`）或 `AttentionProvider` 中硬编码长篇对话剧本、推销话术或已删除的死工具名（如 `notify_skin_diary_chat`、`肌肤日记助手`）盖过 `STABLE` 规范

**高敏需确认动作**:
涉及用户隐私采集或修改个人资产的动作（包括启动镜面拍照、删除或替换护肤柜已有产品、增删每日定时提醒），必须获得用户本人明确点击确认卡或口头确认后才能真正执行；纯读取类动作则无需反复询问直接执行。
_Avoid_: 未经确认静默删改、连查天气和读报告都反复追问确认

**后端拍照口播**:
主 Agent 触发镜子拍照动作后，由后端或硬件层播放的倒计时、看镜头、拍照提示等语音。主 Agent 只判断用户是否同意拍照并触发一次拍照动作，不负责说倒计时和快门话术。
_Avoid_: 主 Agent 说咔嚓、重复倒计时

**硬件新手期**:
用户在硬件端完成首次拍脸、基础图片分析和首次肌肤日记之前的初次体验。目标是让用户觉得镜子能陪她聊，也能真的看见她，并给出当下有用的护理方向，不是强迫用户完成表单式 onboarding。
_Avoid_: 必填 onboarding、首次自拍上传流程

**产品推荐触点**:
对话里出现护肤问题、生活场景、在用产品问题、成分疑问或真实系统事件时，产生的产品相关建议机会。触点本身不等于可以推荐具体产品，也不等于可以修改用户记录。
_Avoid_: 销售话术、强行推荐

**具体产品边界**:
助手不主动推荐能唯一指向品牌、SKU、产品型号、购买链接或销售渠道的内容。如果用户已经主动提到某个具体产品，助手可以围绕适配度、质地、成分和用法讨论。
_Avoid_: 品牌推荐、SKU 推荐、购买引导

**成分方向**:
用成分类别、产品品类、质地、使用标准和适配条件来给建议，而不是给出唯一具体产品。用户要求推荐时，这是默认的安全推荐方式。
_Avoid_: 产品名、购买链接

**天气城市信息**:
仅用于本轮天气与防晒保湿建议的即时城市级环境信号（优先通过网络请求自动静默识城或读取已授权缓存，绝不主动弹窗骚扰），用完即弃，严禁写入任何长期或短期记忆。
_Avoid_: 将城市写入记忆本、无故弹出定位授权框、编造已永久保存城市

**关键行为场景**:
从长对话样本中抽出来的可回归行为要求。它关注是否遵守边界、是否触发正确工具、是否自然承接用户，而不是逐字复刻样本文案。
_Avoid_: 逐字样本测试、把示例品牌或口播塞进主 Agent
