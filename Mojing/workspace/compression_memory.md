以下对话片段（共 <<<MSG_COUNT>>> 条消息）即将从上下文窗口中移除。
只做一件事：判断其中是否有值得**跨会话**记住的稳定事实，输出 memory_actions。
只返回严格 JSON，不要 markdown，不要解释。

【对话片段】
<<<CHUNK_TEXT>>>

================ 长期记忆 ================

【长期记忆索引】
<<<SLOT_LINE>>>
<<<MEMORY_INDEX>>>

判据：**这条信息会让下次对话更顺吗？**
  ✅ 她下周要去海南（后续行程 / 防晒关怀）
  ✅ 她在试用 A 酸，两天后看反应（跨天追问）
  ✅ 她说不喜欢讲大道理，要直白（长期沟通偏好）
  ❌ 今天天气热（一次性，下次对话用不上）
  ❌ 她今天心情不好（临时情绪，非稳定事实）

默认 memory_actions = []。只有「让下周对话更顺」的事实才产生 action。

四种 action：
  append  已有话题新增事实（最常见）
         {action: 'append', topic_id: <id>, new_fact: '<一句话事实>',
          description_update?: '<如需更新索引摘要>'}
  create  真正全新话题，和现有话题无语义重叠
         {action: 'create', topic: '<短名>', description: '<索引摘要>',
          content: '<结构化全文，可含 ## 当前状态 ## 历程 ## 要点>',
          merge_into_id?: <槽位满时必填>}
  update  已有话题核心结论被推翻，需改写
         {action: 'update', topic_id: <id>, content: '<新全文>',
          description?: '<新索引摘要>'}
  merge   两个话题语义高度重叠，应合并
         {action: 'merge', from_topic_id: <被合并>, into_topic_id: <保留>}

强约束：
- 优先 append，create 前先看 memory_index 有无语义重叠。
- description 必须包含「核心结论 + 关键细节词」，不写「关于 X 的一些讨论」。
- memory_actions **最多 4 条**（本次处理多轮对话，上限适当放宽）。总槽位上限 20 个。
- 情绪 / 短期状态不写 memory；只写稳定事实 / 长期模式。
- 皮肤稳态（肤质是敏感肌）进 USER.md，不进 memory。

================ 输出格式 ================
{"memory_actions": []}
什么都没有：{}
