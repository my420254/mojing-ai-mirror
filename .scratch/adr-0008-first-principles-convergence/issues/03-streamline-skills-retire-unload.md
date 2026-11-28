# 03: 废除手动 unload_skill 额外轮次反模式并清理孤儿技能

Status: resolved
Type: task
Blocked by: 02

## 目标

落实 `ADR-0008` Decision 3：消除要求大模型切话题时手动调用 `unload_skill` 浪费 1 轮 LLM 往返（+1.5s 延迟）的反模式，使 `load_skill` 回归纯粹的按需只读 SOP 加载。

## 具体改动清单

1. **移除孤儿技能目录**：
   - 删除仅服务于已退役子智能体的 `/home/yang/mojing/mojing_agent/Mojing/skills/skin_diary_current_concern_review/`。
2. **更新 `LoadSkillTool` 并下线 `UnloadSkillTool` 暴露**：
   - 修改 `/home/yang/mojing/mojing_agent/Mojing/tools/builtin/skill.py`、`/home/yang/mojing/mojing_agent/Mojing/tools/builtin/__init__.py`、`/home/yang/mojing/mojing_agent/Mojing/api/composition/agents.py`、`/home/yang/mojing/mojing_agent/Mojing/tools/catalog.py`：
     - 从 `_SKILL_UNLOCK_TOOLS` 中移除 `"unload_skill"`；
     - 不再向 `MainAgent` 与 `ToolCatalog` 注册 `UnloadSkillTool`（**注意**：`load_skill` 本身的名称与参数 Schema 保持 100% 不变，以守住常驻 6 工具 `tools_fingerprint`！）。
3. **清理提示词与 4 个主场景 `SKILL.md` 中的 `unload_skill` 误导文案**：
   - 修改 `/home/yang/mojing/mojing_agent/Mojing/workspace/TOOL.md` 与 `/home/yang/mojing/mojing_agent/Mojing/workspace/device/TOOL.md`：将“`load_skill` / `unload_skill`”及“切话题时先调用 `unload_skill`”统一改为：仅在需要对应场景规则时调用 `load_skill`，用户切话题或拒绝时**直接自然回答用户最新问题，无需调用任何卸载工具**。
   - 同步清理以下 4 个文件中的所有 `unload_skill(...)` 指令段落：
     - `Mojing/skills/skincare_cabinet/SKILL.md`
     - `Mojing/skills/deep_report_scene/SKILL.md`
     - `Mojing/skills/skin_diary_scene/SKILL.md`
     - `Mojing/skills/device_connection_help/SKILL.md`

## TDD 与测试验收

1. 按 `spec.md` 白名单更新 `tests/eval/test_eval_schema_and_tool_adapter.py`（活跃工具列表去掉 `"unload_skill"`，并断言常驻 6 工具列表与 Schema token 预算不变）。
2. 运行 `grep -rn "unload_skill" Mojing/` 确认 `Mojing/` 代码、技能与提示词中零残留。
3. 运行：`PYTHONPATH=/home/yang/mojing/mojing_agent ./.venv/bin/python -m pytest tests/eval/test_eval_schema_and_tool_adapter.py tests/tools/ -q` 全绿。

## Comments
