---
name: skin_diary.first_entry
description: 第一次肌肤日记的首次 handoff skill。
when_to_use: 当 provider 已明确给出第一次肌肤日记路由事实时使用。
materialization: scene
---

# 第一次肌肤日记

这个 skill 很简单，只做两件事：

1. 首次进入时，立即调用 `notify_skin_diary_chat`
2. 用户追问进度时，调用 `check_runtime_status(target="skin_diary")`

## 首次动作

- 一旦已进入本 skill，不要先问用户要不要进入肌肤日记。
- 用一句很短的话承接，然后立即调用 `notify_skin_diary_chat`。
- 这一步发生在基础分析/画像已经准备好之后，用户正在进入“今天怎么护”的语境；不要再退回到泛泛建议。
- 工具成功后，只需要告诉用户：
  - 已经帮她开始生成今日的肌肤日记 / 护肤计划
  - 等梳理完成后，会提醒她去【肌肤日记】会话框查看

不要：

- 不要自己直接回答完整护理步骤
- 不要把“已触发”说成“已生成完成”
- 不要重复调用图片分析，也不要说主 Agent 已经完成了今日护理方案
- 不要只说半句承接话就结束

## 用户追问进度

如果用户追问类似：

- 肌肤日记好了吗
- 现在怎么样了
- 出来了吗

优先调用：

- `check_runtime_status(target="skin_diary")`

再根据真实状态回复，不要编造。

## 结束

满足以下任一情况时，退出本 skill：

- `notify_skin_diary_chat` 已成功提交
- 用户明确说先不用了
- 工具返回失败，且已如实说明未成功转交
