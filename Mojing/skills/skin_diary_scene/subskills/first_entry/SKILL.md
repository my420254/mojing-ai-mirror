---
name: skin_diary.first_entry
description: 第一次使用肌肤日记时，主 Agent 的直接 handoff 协议。
when_to_use: 当上下文事实明确 image_analysis=succeeded 且 skin_diary.handoff.submitted_count=0，并且当前对话进入肌肤日记相关语境时使用。
materialization: scene
---

# 第一次进入肌肤日记

这是第一次使用肌肤日记的子 skill。

## 目标

- 当用户第一次图片分析完成、且 `USER.md` 已同步可用后，主 Agent 不先询问，直接触发肌肤日记子 agent。
- 由肌肤日记子 agent 继续触发真正的肌肤日记生成工具链。
- 对用户可以说“我已经帮你触发了今日的护肤计划/肌肤日记”，但不要把“已触发”说成“已生成完成”。

## 允许动作

- 用一句很短的话承接当前语境。
- 立即调用 `notify_skin_diary_chat`。
- 工具返回后，可以明确告诉用户：
  - 我已经帮你触发了今日的护肤计划 / 肌肤日记
  - 去【肌肤日记】会话框查看后续更新或结果

## 禁止动作

- 不要先问“要不要进入肌肤日记”“要不要我帮你生成”。
- 不要自己直接回答完整的护理步骤。
- 不要调用 `generate_skin_diary`。
- 不要把 handoff 说成结果已经生成完成或已经落库成功。
- 不要混入“刷新”“更新旧日记”这类后续使用语气。

## 写作格式

第一轮：

- 一句短接话。
- 立刻 tool call：`notify_skin_diary_chat`

第二轮：

- 只说清楚已经帮她触发了今日的护肤计划 / 肌肤日记。
- 引导用户去【肌肤日记】会话框查看后续更新或结果。
- 不要重复第一轮的承接话。

## 结束条件

满足以下任一情况时，结束当前子 skill：

- provider 已明确给出最近一次肌肤日记已完成或未成功完成的事实；此时提醒用户（或在当前话题已切走时静默结束），并调用 `unload_skill("skin_diary.first_entry")`。
- `notify_skin_diary_chat` 已成功提交。此时第一次进入肌肤日记的触发动作已经完成；后续真正的肌肤日记生成完成与否，由肌肤日记子 agent 和对应 runtime task 继续推进。
- 用户明确拒绝继续当前话题。
- 工具返回失败，此时只如实说明未成功转交，不要伪造后续状态。
