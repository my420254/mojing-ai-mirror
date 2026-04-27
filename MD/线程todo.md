# 线程 / 并发改造 TODO

> 这份 TODO 不是问题罗列，而是**按范式驱动的改造顺序**。
> 先把抽象写死，再一刀一刀改；每一刀都只收一个最小闭环。

---

## 0. 先写死范式

### 0.1 Turn policy

- [ ] 明确 `tier` 属于 **turn policy**，不是 tool / worker 分类
- [ ] 在文档里固定三层语义：
  - `tier=1`：direct reply，不强制 recall
  - `tier=2`：optional retrieval，可按 query 决定是否 recall
  - `tier=3`：mandatory retrieval，必须先做 memory recall，再进入回答
- [ ] 后续讨论工具/worker 时，不再把 `tier=3` 混进“后台任务”里

### 0.2 Tool contract

- [ ] 明确 tool 只分两类：
  - `inline result tool`
  - `trigger tool`
- [ ] 进一步明确 `trigger tool` 有两种运行形态：
  - `with followup`：`needs_followup=True`，返回 ack 给 LLM，LLM 可以显式告诉用户“已触发”
  - `decoupled`：`needs_followup=False`，返回值会被 loop 丢弃，LLM 不感知，依赖异步结果回流
- [ ] 明确 `needs_followup` 只描述：**这轮 LLM 是否需要拿到工具返回值继续推理**
- [ ] 明确 `needs_followup` **不等于** durable / queue / retry / observability
- [ ] 形成统一约束：
  - `inline result tool`：工具内直接完成工作并返回结果
  - `trigger tool`：工具内只做校验 + 构造任务 + 派发 + 返回 ack，不直接做真正业务

### 0.3 Post-turn execution

- [ ] 明确 turn 后链路只分两类：
  - `durable post-turn task`
  - `best-effort local task`
- [ ] 明确 `memory_extract` 当前属于 **best-effort local**
- [ ] 文档里写死：best-effort 只是当前阶段妥协，不是长期规范

### 0.4 两条架构原则

- [ ] 写死 `stream ≡ task domain`
- [ ] 写死 `ordering scope != stream scope`
- [ ] 写死 durable task 的统一链路：
  - producer 走 `RuntimeServices.submit_task()`
  - worker 注入 `task_state_store`
  - 生命周期进 `nb_runtime_tasks`

---

## 1. 第一刀：建立 trigger tool -> durable task 的标准闭环

> 只动最痛的一块，先别碰所有任务，也先不上 `scope_lock`。

### 目标

- [ ] 消灭 `background` 这个“杂项流”的核心阻塞
- [ ] 建立一套可复制范式：**trigger tool 不做重活，只派发 durable task**
- [ ] 同时补齐可观察性，避免“进 queue 了但 admin 看不见”

### 范围

- [ ] `deep_research`
- [ ] `subagent_dispatch`

### 改造要求

- [ ] `deep_research` 从 `background` 拆到 `deep_research` stream
- [ ] `subagent_dispatch` 从 `background` 拆到 `subagent_dispatch` stream
- [ ] 两者 producer 统一改走 `RuntimeServices.submit_task()`
- [ ] `DeepResearchTool.__init__` 的依赖从 `task_queue` 改为 `runtime`
- [ ] `server.py` 中 `DeepResearchTool` 的工厂注入同步改为传 `runtime`
- [ ] `_enqueue_subagent_task` 闭包从裸 `_task_queue.enqueue(...)` 改为 `runtime.submit_task(...)`
- [ ] 两个 worker 都接入 `task_state_store=task_repo`
- [ ] 不改变用户侧语义：
  - `deep_research` 仍然是“快速触发 + 立即 ack”
  - `notify_skin_diary_chat` 仍然是“快速派发 + 立即 ack”

### 验收

- [ ] `deep_research` / `subagent_dispatch` 不再共享一个 worker
- [ ] 两者都能在 `nb_runtime_tasks` 里看到 queued/running/finished/failed
- [ ] 一个慢 subagent 不再阻塞 deep research 的触发

---

## 2. 第二刀：拆 post-turn domain + 统一 analyze_image 路径

> 把 post-turn domain 拆分和 `analyze_image` 的 trigger 工具路径统一一起做，形成第二个可复用样板。

### 目标

- [ ] 让 `postprocess` 和 `structured_memory` 不再共享同一个 worker
- [ ] 让 `analyze_image` 从 in-tool HTTP 切到 durable task
- [ ] 保持现有主/子 Agent post-turn 语义不变

### 范围

- [ ] `postprocess`
- [ ] `structured_memory`
- [ ] `analyze_image`
- [ ] 子 Agent 的对应变体：
  - `skin_diary_postprocess`
  - `skin_diary_structured_memory`

### 改造要求

- [ ] `postprocess` 留在 `postprocess` stream
- [ ] `structured_memory` 挪到 `topic_tracking` stream
- [ ] 在 `server.py` startup 新增 `topic_tracking_worker`
- [ ] 该 worker 接 `task_state_store=task_repo`
- [ ] executor 注册到该 worker：`structured_memory` + `skin_diary_structured_memory`
- [ ] 主 Agent / 子 Agent 两边统一按 domain 分流
- [ ] `analyze_image` 改为派发 `image_analysis` stream
- [ ] 在 `server.py` startup 新增 `image_analysis_worker`
- [ ] 该 worker 也接 `task_state_store=task_repo`
- [ ] 先**不改** `needs_followup`
- [ ] 先只统一 durable/task 路径，不顺手改用户侧文案或 tool 交互行为
- [ ] 确认 n8n webhook 的幂等 / 重试容忍度

### 验收

- [ ] `USER.md` 更新与 topic tracking 可以跨 stream 并行
- [ ] 图片分析任务进入 `nb_runtime_tasks`
- [ ] webhook 失败有 retry 和状态可查
- [ ] admin 仍能完整看到 post-turn 任务状态

---

## 3. 第三刀：再引入 ordering scope

> 第一阶段先靠“单 worker + domain 拆分”止血；第二阶段再把保序粒度做对。

### 目标

- [ ] 把“保序”从 stream 级收窄到 scope 级
- [ ] 逐步摆脱“单 worker 全局串行”的粗粒度方案

### 改造要求

- [ ] 为每类 durable task 明确 `scope_key`
- [ ] 即便暂时不上锁，也先把 `scope_key` 的计算位置固定下来
- [ ] 设计 scope 示例：
  - `postprocess`：`tenant_key + document_key`
  - `topic_tracking`：`topic_key`（主 Agent = `tenant_key`；子 Agent = `session_key`）
  - `subagent_dispatch`：`session_key`
  - 主/子 turn / cron：继续按 `session_key`

### 暂不要求

- [ ] 暂时不与第一刀/第二刀绑定
- [ ] 暂时不为了 scope_lock 去大改 worker 框架

---

## 4. 第四刀：评估 best-effort local 是否升格

### 当前暂时保留 best-effort 的

- [ ] `memory_extract`

### 后续观察点

- [ ] 是否频繁出现“Agent 不记得以前说过的话”
- [ ] 是否经常需要靠日志排查 memory_extract 失败
- [ ] 是否需要把 memory_extract 也纳入 admin 可见任务流

### 触发升格条件

- [ ] 如果 best-effort 失败开始影响真实体验，就把 `memory_extract` 升格为 durable task

---

## 5. 每一刀都必须遵守的约束

- [ ] 一次只改一个闭环，不同时改 tool 语义、worker、scope_lock
- [ ] 优先改执行模型，不顺手改用户可见行为
- [ ] durable task 一旦入队，就必须是“可观察”的，不接受半接入状态
- [ ] 文档先行：每刀开始前先更新 `线程问题.md` 中的范式描述
- [ ] 新增 durable task / tool 时必须先过 checklist：
  - 它的 task domain 是什么？→ 决定 stream 名
  - 它的 `scope_key` 是什么？→ 即便暂时不上锁，也先在 executor 入口算出来
  - 它是 `trigger` 还是 `inline result`？→ 决定 tool 内做什么
  - `needs_followup` 怎么定？→ 只看 LLM 是否需要这个返回值
  - 失败了怎么办？→ durable 走 worker 重试；best-effort 必须写明日志路径
- [ ] 验证优先看三件事：
  - 是否还存在跨 domain 阻塞
  - 是否进了 `nb_runtime_tasks`
  - 是否改变了用户可见对话语义

---

## 6. 当前推荐推进顺序

- [ ] 第一步：`deep_research` / `subagent_dispatch`
- [ ] 第二步：`postprocess` / `structured_memory` / `analyze_image`
- [ ] 第三步：`scope_key` / `scope_lock`
- [ ] 第四步：评估 `memory_extract`
