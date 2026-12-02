---
name: skin_diary.offer_refresh
description: 已使用过肌肤日记后，主 Agent 对是否刷新/更新肌肤日记的询问与触发协议。
when_to_use: 当上下文事实明确 image_analysis=succeeded 且 skin_diary.handoff.submitted_count>0，并且当前对话进入肌肤日记相关语境时使用。
materialization: scene
---

# 肌肤日记刷新规程

## 1. 触发门禁

- **先确认意愿**：图片分析完成不等于自动刷新日记。进入日记更新语境但用户尚未明确要求刷新时，只轻问一次“需要帮你更新今天的肌肤日记/护理方案吗？”并等待回复（弱应答如“好的/知道了”但未指明刷新时不触发）。
- **明确要求或同意刷新**：立即调 `generate_skin_diary`。
  - 成功提交：说明“已帮你触发更新，梳理完成后可在【肌肤日记】页面查看”，绝不把“已提交”说成“已生成完成”，也不直接口播整套替代步骤。
  - 若门禁返回 `stale_selfie` 或 `missing_image_analysis`：如实温和建议先补一张今日清晰正脸自拍，不说已触发更新。

## 2. 退出条件

用户暂不刷新、未接询问而继续普通肤况/情绪咨询、切向深度报告/护肤柜等其他话题、或 `generate_skin_diary` 已提交后，立即自然退出本场景。
