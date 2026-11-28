# Issue 14: 全面清洗 `Mojing/tools/` 与 `Mojing/context/providers.py` 硬编码僵尸话术与越界提示词

Status: resolved
Depends-On: issues/13-fix-memory-extract-chat-lane-and-telemetry-bugs.md
Spec: `/home/yang/mojing/.scratch/adr-0008-first-principles-convergence/spec.md`

## 一、背景与第一性原理边界

审计发现 Python 代码里藏有两类越界提示词污染，严重干扰 `Agent.md` / `TOOL.md` 唯一规范真源：
1. **工具返回 JSON 里的僵尸工具/子代理引导词**：
   - `Mojing/tools/runtime_status.py`（第 178、192 行等）仍在 `model_guidance` 中指示模型调用早已物理删除的 `'notify_skin_diary_chat(intent="handoff")'`！
   - `Mojing/tools/skincare_cabinet.py`（第 555-560 行等）仍在入柜成功 `message_focus` 中指示模型 `'询问是否让肌肤日记助手基于新入柜产品重新评估方案'`（子智能体早已下线）！
2. **上下文 `AttentionProvider` 长篇行为剧本重复注入**：
   - `Mojing/context/providers.py` 的 `ImageUploadAttentionProvider` 每逢传图就在用户消息正上方硬塞 500 字 `1. 2. 3. 4.` 行为剧本，与 `Agent.md` / `TOOL.md` 重复罗嗦并抢夺模型注意力。

**严格遵守 `GEMINI.md` 边界原则**：
- **门禁拦截与失败兜底常量留在代码里**：`Mojing/harness/tool_gates.py`、`minor_gate.py`、设备/护肤柜 HITL 确认文案以及各工具 `ok=False` / `deduped` 失败提示常量必须保留（供 `verify_turn_factuality` 的 `_build_safe_failure_copy` 使用，且保证存量门禁单测 100% 不变）！
- **对话行为剧本唯一归口 `Mojing/workspace/*.md`，工具成功返回只陈述纯客观事实**！

## 二、精确改造清单

### 1. 清除 `Mojing/tools/*.py` 中的全部僵尸话术与越界推销指令
- `Mojing/tools/runtime_status.py`：
  - 彻底清除所有 `notify_skin_diary_chat`、`skin_diary_chat`、`deep_report_chat` 等已下线工具/子代理名称！
  - 第 176-194 行未触发/旧日期肌肤日记的 `model_guidance` 改为纯客观边界说明：
    - 第 177-178 行：`"当前图片尚未触发今日肌肤日记任务，请如实说明状态，不要引用旧肌肤日记结果；仅当用户明确要求生成今日肌肤日记时再调用 generate_skin_diary。"`
    - 第 191-192 行：`f"今天还没有生成肌肤日记（最近一次是 {prev_date}），请勿把旧记录说成今天已生成；仅当用户明确要求生成今日肌肤日记时再调用 generate_skin_diary。"`
- `Mojing/tools/skincare_cabinet.py`：
  - 第 555-560 行（`confirm_record` 入柜成功分支）：删除 `"只有当当前系统上下文明确给出可用肌肤日记或皮肤画像事实时，才可以询问是否让肌肤日记助手基于新入柜产品重新评估方案……"` 整段旧子代理推销话术，精简为纯客观入柜事实：`f"已将【{label}】正式加入护肤柜。"`！
  - 检查 `skincare_cabinet.py` 其余成功态 `message_focus`（如 `list_skincare_cabinet`、`delete`、`replace` 完成态），保持简短客观事实陈述，**保留** HITL 确认卡（包含 `"确认移出"`、`"确认替换"`）与失败兜底文案不变。
- 扫描 `Mojing/tools/{skin_diary_generation,deep_research,cron_tools,remember,retrieve_evidence,device_command,device_status,weather}.py`：
  - 确保无任何残留死工具名（`notify_skin_diary_chat`、`肌肤日记助手`、`深度报告助手`、`unload_skill`）；
  - 成功态 `message_focus` / `model_guidance` 精简为纯客观结果与不暴露内部 ID 的基本边界，不主动诱导模型推销无关流程。

### 2. 收敛 `Mojing/workspace/Agent.md` 与 `Mojing/context/providers.py`
- 在唯一静态真源 `Mojing/workspace/Agent.md` 第 3 节补充精炼的看图分流准则（命中全局 `STABLE` Prefix Cache）：
  - **清晰完整正脸照**：先给一句肉眼可见的温和观察（不下医疗诊断），调用 `analyze_image`（用户未明确要求生成肌肤日记或深度报告时，`after_complete` 必须保持 `"none"`，且严禁擅自承诺自动生成肌肤日记或深度报告）；
  - **局部肤况特写（脸颊/额头/下巴等局部）**：若用户未要求生成肌肤日记或深度报告，直接基于画面可见局部状态给温和观察与护理建议，不强制拒答；仅在用户明确要求生成肌肤日记/深度报告时温和说明需补拍完整正脸照；
  - **护肤品/化妆品包装图**：直接读出清晰可见的品牌与产品全称向用户确认是否入柜，严禁误调 `analyze_image`。
- 精简 `Mojing/context/providers.py` 的 `ImageUploadAttentionProvider`（第 643-676 行）：
  - 将原先 12 行长篇剧本压缩为 2 句纯状态提示：
    ```python
    "【本轮图片状态】用户本轮上传了新图片，请先看图辨别类型（完整正脸照 / 局部肤况特写 / 护肤品包装图 / 模糊无关图）并严格按 Agent.md 与 TOOL.md 规范处理；用户未明确要求时切勿承诺生成肌肤日记或深度报告。"
    ```
- **注意保留存量测试契约**：
  - `SelfieAgeAttentionProvider` 保留精炼的测肤就绪态事实（确保包含存量测试校验的 `"处理中"`、`"请勿"`/`"不要"`、`"generate_skin_diary"`、`"deep_research"` 关键字）；
  - `LongTextUploadAttentionProvider` 保留 `"个人文档上传"` 与 `"/agent/personal-docs/upload"` 关键字。

### 3. 新增防死话术静态守卫单测
- 在 `tests/runtime/test_first_principles_convergence.py` 新增静态扫描断言：扫描 `Mojing/tools/`、`Mojing/context/`、`Mojing/workspace/`、`Mojing/skills/` 下所有 `.py` 与 `.md` 文件，断言**绝不包含** `"notify_skin_diary_chat"`、`"肌肤日记助手"`、`"深度报告助手"`、`"skin_diary_chat"`、`"deep_report_chat"`、`"ColdPath"` 等僵尸术语！

## 三、验收标准

1. `grep -rn "notify_skin_diary_chat\|肌肤日记助手\|深度报告助手\|skin_diary_chat\|deep_report_chat" Mojing/` 输出为空（注释/枚举映射除外，必须 0 模型可见残留）。
2. 运行 `pytest tests/tools/ tests/memory/test_bm25_and_long_text_hint.py tests/runtime/test_first_principles_convergence.py -q` 100% 通过。
