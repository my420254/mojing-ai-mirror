# Memory 优化 + Dreaming 机制设计

> 状态：已评审定稿 ｜ 日期：2026-06-05
> 范式参考：Letta sleep-time compute（空闲时用后台算力反刍并重写已有记忆）
> 关联文档：`docs/skin-memory-design.md`（皮肤指标记忆子系统，Phase 3 与本设计共享"空闲整理"思想，但二者独立交付）

---

## 1. 背景与目标

现有对话记忆（`nb_memory_entries`）只有"写入时仲裁"（`memory_extract.py` 的 create/append/update/merge），没有事后整理：重复对话线、过期 follow_up、相对时间腐烂、僵尸条目都会永久留存。本设计交付三件事：

1. **修复现有 memory 代码的 6 个缺陷**（独立于 dreaming，可单独验收）；
2. **手术式优化 `compression_memory.md`**（4 处修改，主体结构不动）；
3. **新增 dreaming 机制**：会话空闲时触发一次后台整理，用 pro 模型反刍全量记忆并重组。

### 1.1 范围决策（评审已确认）

| 决策点 | 结论 |
|---|---|
| 参考范式 | Letta sleep-time compute |
| dreaming 工作范围 | **只整理 `nb_memory_entries`**；不碰 USER.md / SOUL.md（USER.md 仅作只读参考），不做 greeting 预演 |
| 触发时机 | **空闲 debounce**（轮询检测"空闲 ≥ 阈值 且 memory 有变动"），非夜间定时 |
| 模型 lane | **pro 主模型**（重写已有记忆，写坏比漏提取更伤；频次低成本可控） |
| 第一期 source | 只 dream `source='main'`；subagent source 结构相同，后续加参数即可 |

### 1.2 非目标

- 不做向量检索（`retrieve(query)` 被忽略的问题留给皮肤记忆设计稿 Phase 2）；
- 不动 tool result 200 字符截断；
- 不实现皮肤记忆子系统 Phase 3 的夜间汇总（另一系统）；
- 不新增 stream / worker（复用 MEMORY_EXTRACT）。

---

## 2. 现状梳理

会话模型：一个用户 = 永续单 session（`main:{user_id}`），窗口滑动。

| 环节 | 实现 | 位置 |
|---|---|---|
| 写入触发 | 仅在上下文压缩时：掉出窗口的消息 → durable task → hook_llm 仲裁 | `session_store.py:197` → `memory_extract.py` |
| 仲裁 | create/append/update/merge 四 action，20 槽位软约束 | `compression_memory.md` |
| 读取 | 每轮注入 `# Memory` 索引（topic—description, top_k=20）；正文靠 `retrieve_evidence` 工具打开 | `providers.py:105`、`evidence/retrievers.py` |
| 画像 | USER.md/SOUL.md 由 postprocess editor 每轮独立维护 | `postprocess.md` |
| 可复用基建 | TaskWorker 流 + scope_key 串行 + `WaitExternalTaskMonitor` 轮询模式 + `nb_tenant_state` 休眠列 `last_user_activity_at` | `container.py`、`triggered_monitor.py` |

### 2.1 已确认的缺陷

1. **LRU 失真**：每轮索引注入会 `_touch` 全部 20 条（`memory_repo.py:94`）→ `last_referenced_at` 全部一样，"最近用过"信号失效。
2. **中文 token 计数失效**：`token_count = len(content.split())`（`memory_repo.py:37`），中文无空格整段算 1。
3. **僵尸记忆**：20 槽位纯靠 prompt 提示，代码不强制；第 21+ 条写进库但永远排不进 top_k，不可见也不清理。
4. **无日期注入**：`compression_memory.md` 无当前日期变量，"昨天上传首次自拍"写入三天后即错误。
5. **无老化机制**：follow_up 型记忆（"明天接着看"）过期后永久留存；content 里的 `memory_type` 字段代码不解析。
6. **topic 错位风险**：append/update/merge 用数字 `topic_id` 映射回列表，LLM 输出错位即写错条目；`max_tokens=1024` 写 4 条六小节正文易截断。

---

## 3. Dreaming 架构与数据流

```
用户 turn 结束（chat.py）
  └─ 写 nb_tenant_state.last_user_activity_at（激活休眠列，UTC）

MemoryDreamMonitor（新，仿 WaitExternalTaskMonitor，60s 轮询）
  └─ SQL 找候选租户：
       idle:  last_user_activity_at < UTC_NOW - 30min
       dirty: max(nb_memory_entries.updated_at) > memory_dreamed_at（新列）
  └─ 命中 → 先标记 memory_dreamed_at = UTC_NOW（入队即标记，防重复入队）
  └─ 入队 TaskEnvelope(task_type="memory_dream")
       stream    = MEMORY_EXTRACT（复用现有流，不加新 stream/worker）
       scope_key = "memory_extract:{tenant}:main"（与提取同 key → 串行）

memory_extract_worker（现有 worker，executors map 加一个 task_type）
  └─ make_memory_dream_executor：
       1. 读全量条目（含 20 名以外僵尸，不 touch）+ 当前北京日期 + USER.md 只读参考
       2. 一次 pro 模型调用（dream_memory.md prompt）
       3. 输出 merge / update / delete actions（禁止 create）
       4. topic 字符串回显校验 → 逐条执行
       5. 审计：nb_memory_dream_runs 存 before 快照 + actions + status
```

### 3.1 关键决策

| # | 决策 | 理由 |
|---|---|---|
| D1 | 复用 MEMORY_EXTRACT stream，不新开流 | 同一 worker 顺序消费，单实例内 dream 与 extract 绝对串行；跨实例并发风险与现状持平（scope_lock 本就只管进程内）；省一条流一个 worker |
| D2 | 入队即标记 `memory_dreamed_at` | executor 失败顶多漏一轮，下次 memory 有新变动自然重触发；自愈、无卡死风险。dreaming 是增强不是正确性必需 |
| D3 | 时钟统一用 UTC | `memory_repo` 写 `updated_at` 用 python `utcnow`，故 dreamed_at 标记与比较一律 `UTC_TIMESTAMP()`，避免与 DB server 时区差 8 小时导致 dirty 判断错乱 |
| D4 | 单次 pro 调用，不做多步 agent | ≤20 条记忆 ≈ 6k tokens，一次调用看到全部状态；Letta 用多步工具是因为其记忆超出上下文，我们不超 |
| D5 | 用户回来撞上 dreaming 不加锁 | 逐条 UPDATE/DELETE 行级原子；最坏情况某轮索引短暂多一条已合并条目，影响轻微 |

### 3.2 配置（`Mojing/config.py` 新增 `make_memory_dream_config()`）

| 环境变量 | 默认 | 含义 |
|---|---|---|
| `MEMORY_DREAM_ENABLED` | true | 总开关（monitor 不启动），线上逃生门 |
| `MEMORY_DREAM_IDLE_MIN` | 30 | 空闲阈值（分钟） |
| `MEMORY_DREAM_POLL_S` | 60 | monitor 轮询间隔（秒） |
| `MEMORY_DREAM_MAX_ACTIONS` | 10 | 单次执行 action 上限 |

---

## 4. Dream Prompt 与安全护栏

### 4.1 `Mojing/workspace/dream_memory.md`（新文件，自动进 `/admin/editor`）

角色 = compression_memory.md 同一个"连续记忆整理员"的空闲反刍模式。模板变量：`<<<TODAY>>>`（北京时间+星期）、`<<<ENTRY_COUNT>>>`、`<<<ENTRIES>>>`（编号+topic+description+content 全文+created_at/updated_at）、`<<<USER_PROFILE>>>`（只读参考，仅用于判断 memory 是否已被画像覆盖）。

整理任务（按优先级）：

1. **merge** 语义重复的对话线 —— 与 extract 的 merge 不同，**要求 LLM 输出融合后的正文**（非拼接），这是 pro 模型空闲算力的核心价值点；
2. **update** 改写过期结论：过期 follow_up 改写为可承接的回顾态；相对时间换算为绝对日期；append 堆积出的矛盾收敛为当前有效结论；
3. **delete** 彻底失效、无承接价值、已被 USER.md 完全覆盖、或排位 20 开外且无价值的僵尸；
4. 条目数 > 20 时必须压到 ≤ 20（优先 merge，其次 delete）。

禁止：create、发明事实、把 memory 改写成画像/流水账、破坏 content 六小节结构。

输出严格 JSON `{"dream_actions": [...]}`；每个 action 必须带 **topic 字符串回显** 与 **reason**（审计用）；常态输出空数组。

### 4.2 安全护栏（代码层硬约束，不依赖 prompt 自觉）

| 护栏 | 规则 | 防什么 |
|---|---|---|
| topic 回显校验 | action 的 `topic` 必须与 `topic_id` 指向的 DB 条目精确一致，不符 → 跳过 + warning | LLM 序号错位写错条目 |
| action 上限 | 单次最多执行 10 条 | 失控大改 |
| delete 上限 | 单次最多 delete 5 条 | LLM 清空记忆 |
| 只减不增 | 执行后条目数 ≤ 执行前；create 在 parser 层拒绝 | dreaming 越权造数据 |
| before 快照 | 执行前全量条目 JSON 落审计表 | 写坏可人工恢复；diff 是调 prompt 的素材 |

### 4.3 审计表

```sql
CREATE TABLE nb_memory_dream_runs (
  id              BIGINT AUTO_INCREMENT PRIMARY KEY,
  tenant_key      VARCHAR(128) NOT NULL,
  source          VARCHAR(64)  NOT NULL DEFAULT 'main',
  status          VARCHAR(16)  NOT NULL,        -- succeeded | failed | noop
  entry_count_before INT NOT NULL,
  entry_count_after  INT NOT NULL,
  before_snapshot_json JSON NOT NULL,
  actions_json    JSON NULL,
  error           TEXT NULL,
  created_at      DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  KEY idx_dream_tenant (tenant_key, created_at)
);
```

每用户每天最多几次、每次 ~20KB，第一期不做清理策略。

---

## 5. 现有代码修复（6 项，独立验收）

| # | 修复 | 位置 |
|---|---|---|
| 1 | `retrieve()` 加 `touch: bool = False`，默认不刷 LRU；新增公开 `touch(keys)`；仅 `retrieve_evidence` 真正选中记忆时 touch 那几条 | `memory_repo.py:62`、`evidence/retrievers.py` |
| 2 | `token_count` 改用 `simpleclaw.context.compressor.estimate_content_tokens`（依赖方向 Mojing→simpleclaw 合法） | `memory_repo.py:37` |
| 3 | `_run_extraction` 渲染 `<<<TODAY>>>`（北京时间+星期） | `memory_extract.py:192` |
| 4 | extract 的 `max_tokens` 1024 → 2048 | `memory_extract.py:200` |
| 5 | extract 的 append/update/merge action 增加可选 `topic` 回显字段，给了即校验，不符跳过 + warning（向后兼容） | `memory_extract.py:219` |
| 6 | create 时现存条目 ≥ 30（MAX_SLOTS×1.5）拒绝写入 + warning；20–29 放行留给 dreaming | `memory_extract.py:227` |

新增/修改文件清单：

- 新文件：`Mojing/agent/memory_dream.py`、`Mojing/runtime/memory_dream_monitor.py`、`Mojing/workspace/dream_memory.md`、`tests/test_memory_dream.py`
- 修改：`memory_repo.py`（`retrieve_all()` / `touch()` / token 计数）、`memory_extract.py`（修复 3-6）、`tenant_state_repo.py`（`touch_user_activity()` / `list_dream_candidates()` / `mark_dreamed()`）、`database.py`（一表一列）、`config.py`（dream config）、`container.py`（接线）、`chat.py`（活跃时间写入）、`compression_memory.md`（4 处）

## 6. compression_memory.md 修复（4 处手术式修改）

1. 头部加 `今天是 <<<TODAY>>>（北京时间）。`
2. 写法原则加一条：所有时间表述必须用绝对日期（"6月4日"而非"昨天"），对话中的相对时间必须换算后写入；
3. "好的写法"示例同步改为绝对日期版本；
4. append/update/merge 输出格式各加 `"topic": "<原topic名，照抄>"` 回显字段（配合代码修复 #5）。

---

## 7. 错误处理

| 层 | 失败场景 | 处理 | 后果边界 |
|---|---|---|---|
| Monitor | 候选 SQL 异常 | log warning，下一 tick 重来 | 本 tick 不触发 |
| Monitor | 入队失败（标记已写） | log warning，不回滚标记 | 漏一轮；下次 memory 变动自然重触发（自愈） |
| Executor | LLM 失败/超时 | `TaskExecutionResult.failed`，审计 `status=failed` | memory 零修改 |
| Executor | JSON parse 失败 | noop + log raw 前 200 字符 | 同上 |
| Executor | 单条 action 失败 | log + 继续下一条（与 `_execute_memory_action` 同语义） | 部分执行可接受，单条原子 |
| Executor | 护栏拦截 | 跳过 + warning，计入审计 | 宁可少整理，不写错 |
| 全局 | 线上事故 | `MEMORY_DREAM_ENABLED=false` 一键关停 | 最终逃生门 |

原则：**dreaming 的任何失败都不能比"没有 dreaming"更糟** —— 快照先落库、护栏在代码层、标记先行防卡死，三道保险都不依赖 LLM 行为。

## 8. 测试策略

惯例：`unittest.IsolatedAsyncioTestCase` + mock repo，无 MySQL。

**单元测试（`tests/test_memory_dream.py`）：**

1. Monitor 判定：idle+dirty 才入队；只 idle 不 dirty 不入队；入队即标记后同 tick 不重复入队；
2. Executor 主路径：构造 entries + 假 LLM actions → 验证 DB 调用序列、merge 用 LLM 重写正文、审计行字段完整；
3. 护栏全覆盖：topic 回显不符跳过；action >10 截断；delete >5 拒绝多余；create 被拒；执行后条目数不增；
4. 失败语义：LLM 抛错 → failed + 零修改；parse 失败 → noop；单条失败不阻断后续。

**修复项回归（加进现有测试文件）：**

5. 纯中文 content 的 token_count ≈ 字数×0.7 而非 1；
6. `retrieve(touch=False)` 默认不刷；`touch(keys)` 只刷指定条目；
7. extract 渲染含 `<<<TODAY>>>`；max_tokens=2048；30 条硬顶拒绝 create。

**E2E（可选，不阻塞第一期）**：`script/scenarios/` 加 dream 场景，in-process 调 executor，人工 review 改写质量 —— 定位是调 prompt 的工具而非回归测试。

## 9. 验收标准

构造含「重复线 ×2、过期 follow_up ×1、相对时间 ×1、僵尸 ×3（共 23 条）」的记忆集，跑一次 dream 后：

- 条目 ≤ 20；
- 重复线已合并（正文为融合重写而非拼接）；
- follow_up 已改写为回顾态；
- 相对时间表述（"昨天/明天"）已全部替换为绝对日期；
- `nb_memory_dream_runs` 能完整回放这次整理（before 快照 + 带 reason 的 actions）。
