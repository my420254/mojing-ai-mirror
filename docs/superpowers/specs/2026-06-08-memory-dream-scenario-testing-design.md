# memory + dream 场景测试 & 中途操作可观测性 设计

> 状态：已评审，待写实现计划 ｜ 日期：2026-06-08
> 角色：本设计是**测试 harness 侧**工作，为 `2026-06-08-skin-tracking-memory-dream-design.md`（皮肤追踪 memory+dream，下称"功能 spec"）提供端到端验收场景与可观测性。功能本身由另一 agent 并行实现，本设计不改功能代码。
> 边界：所有改动落在 `script/runner/`（in-process 场景 runner）与 `script/scenarios/memory/`。**不改 `simpleclaw/` generic 框架，不改 `Mojing/` 功能代码，不改生产 dream 轮询周期。**

---

## 1. 背景与目标

### 1.1 现状（代码事实）

- **in-process runner**（`script/runner/runner.py`）构建真实 container 并直接驱动 agent，启动了**全部** worker，含 `memory_extract` 与 `dream-monitor`（`Mojing/api/container.py:663-669`）。
- **memory 写入已可实时观测**：`script/runner/memory_watch.py` 用 class-level monkeypatch 包 `MySQLMemory.store/delete`，按当前 turn 指针实时打 `MEMORY turn=… action=create/update source=… topic=…` 进 `{scenario_id}.log`。
- **MEM04**（`script/scenarios/memory/MEM04_skin_trend_default_injection.yaml`）已 seed 鼻翼黑头 轻→重→轻 profiles 并验证趋势进记忆，但 hard 断言仅 `reply_non_empty`。
- **dream 当前完全不可观测、也不会在场景内触发**：`MemoryLedgerDreamMonitor` 平时 60s 轮询、只挑 `status='applied'` 的 ledger（`dream_monitor.py:58-93`），且经 admission（空闲/冷却/scope）门控。几秒跑完的场景既不会触发 `check_once()`，也没有任何日志记录 ledger 生命周期 / dream job / apply。
- **ledger 已有 `metadata` 字段且为合并写**（`memory_ledger_repo.py:112-171`）：`update_ledger(metadata={...})` 读现值→更新键→写回，新增键纯增量、不改行为、不增 DB 写。

### 1.2 目标

1. 让场景能在数秒内**按需触发并跑完 dream**，而不是干等 60s 轮询。
2. 把 **memory 与 dream 的中途操作**（ledger 生命周期、dream job 状态、apply/draft、数字护栏 verdict）实时打进 `.log`。
3. 额外产出一个**独立的终态快照文件**，一眼看清"最终存了什么记忆 + dream 改了什么"，无需手动捞库。
4. 按功能 spec §7 的验收点，给 MEM04 补齐 hard 断言，并新增一个专测 dream 的场景（TDD：功能未落地前允许先红）。

### 1.3 非目标

- 不写 `tests/` 单元测试（护栏/concern→主题映射/注入置顶的纯函数单测更适合放 `tests/`，本轮只覆盖 `script/scenarios/memory`，另起一轮再做）。
- 不拆超过两个场景。
- 不改 generic 框架；不改生产 admission/轮询逻辑（仅加 test-only 旁路）。

---

## 2. 核心决策

| # | 决策 | 理由 |
|---|---|---|
| D1 | dream 触发用新 `scenario_action: run_dream_now`，编排 `check_once()` + 轮询 job 直到完成 | 场景几秒跑完，不能依赖 60s 轮询；同步编排可断言 |
| D2 | `run_dream_now` 带 `bypass_cooldown: true`，**仅对 `test_*` tenant 生效** | admission 冷却会把数秒内的 dream 挡掉，导致测不到；复用现有"仅 `test_*` 可写"判定思路，不动生产逻辑 |
| D3 | dream 中途操作用新 `dream_watch.py` 观测，与 `memory_watch.py` 对称（monkeypatch+restore，按 tenant 过滤） | 与现有风格一致；同进程多场景不串扰 |
| D4 | 数字护栏 verdict 走**约定 metadata 落点**（功能方写 `ledger.metadata.guardrail`），观测器只读不 patch | 避免测试 harness 与护栏内部函数名耦合；spec §4.3 本就要求审计入 metadata，键名敲死即可 |
| D5 | dream 的 skin apply 写入复用 `memory_watch`，仅把 phase 指针打成 `dream` 加以区分 | apply 走 `UpsertMemoryEntryTool→MySQLMemory.store`，已被 memory_watch 捕获 |
| D6 | 终态快照独立成 `{scenario_id}.memory.md`，`SCENARIO END` 时直接查库渲染 | `.log` 是实时轨迹，终态快照是人读的最终状态；runner 已有直接 SQL 先例 |
| D7 | 断言按功能 spec 写（TDD，允许先红），覆盖收敛为 MEM04 加强 + 新增 MEM05 | 作为另一 agent 的验收闸门；功能对了自然转绿 |

---

## 3. 架构与数据流

```
场景 YAML ─► runner
   │  每 turn 设 memory_watch / dream_watch 的 phase 指针
   ▼
[压缩触发] ─► memory_extract worker ─► 写 nb_memory_entries（memory_watch 捕获）
   │                                 └─► ledger status pending→extracting→applied
   │                                       + metadata.guardrail（功能方写，dream_watch 读）
   ▼
[run_dream_now turn]
   ├─ dream_monitor.check_once(bypass_cooldown for test_*) ─► 排 dream job（dream_status→candidate）
   ├─ 轮询 dream_repo.get_job 直到 completed / 超时
   │     └─ DreamExecutor→MojingDreamSubagentRunner：合并多行/精炼归因
   │          ├─ memory_type:skin 条目 → apply（memory_watch 捕获，phase=dream）
   │          └─ 普通 source='main' 条目 → draft-only（artifact applied_at=NULL）
   ▼
[SCENARIO END] ─► 查库渲染 {scenario_id}.memory.md（终态快照）
```

中途事件实时进 `.log`：
```
LEDGER  turn=2  ledger=memledger_ab12  status=applied  dream_status=pending
GUARDRAIL turn=2  verdict=accept  rejected=[]  checked_lines=3
DREAM   turn=dream  job=dj_77  status=running  owner=memory_ledger:memledger_ab12
MEMORY  turn=dream  action=update source=main topic=毛孔与黑头问题  desc=鼻翼黑头先加重后改善…
DREAM   turn=dream  job=dj_77  status=completed  artifact=draft:memory-ledger:memledger_ab12
LEDGER  turn=dream  ledger=memledger_ab12  dream_status=reviewed  dream_job_id=dj_77
```

---

## 4. 组件设计

### 4.1 `dream_watch.py`（新，`script/runner/`）

与 `memory_watch.py` 对称：monkeypatch + restore，按 tenant 过滤，按 turn 指针归属，实时写 `.log`。包两层：

- `MemoryLedgerRepository.update_ledger` → 记 `status` / `dream_status` 转换 + metadata 关键键（`guardrail`、`dream_skip_reason`、`dream_job_id`）。日志前缀 `LEDGER` / `GUARDRAIL`。
- `DreamRepository.update_job_status` / `save_artifacts` → 记 dream job `candidate→admitted→running→completed`、artifact `status=draft/applied`。日志前缀 `DREAM`。

提供 `set_phase()`（同 memory_watch），runner 在 `run_dream_now` 期间把指针设为 `dream`。`install/uninstall` 由 runner 在 finally 中成对调用。

### 4.2 `memory_watch.py` 增强（最小改动）

- runner 在 `run_dream_now` 执行期间把 memory_watch 的 phase 指针设为 `dream`，使 dream 的 apply 写入显示为 `MEMORY turn=dream …`，与 memory_extract 写入区分。
- 无需改 memory_watch 内部逻辑（phase 指针机制已具备）。

### 4.3 `scenario_action: run_dream_now`（runner）

新增分支于 `_apply_scenario_action`：

1. 入参：`bypass_cooldown`（默认 true）、`timeout_s`（默认 60）、`expect_apply`（可选断言钩子）。
2. 校验 tenant 以 `test_` 开头才允许 `bypass_cooldown`；否则忽略旁路并告警。
3. 调 `container.dream_monitor.check_once()`；冷却旁路通过给 admission context 注入 test-only 标记实现（**不改生产 admission 类**，在 runner 侧构造/覆盖 admission context 的冷却字段）。
4. 轮询 `container.dream_repo.get_job(job_id)` 与 ledger `dream_status`，直到 `completed`/`reviewed` 或 `timeout_s`。
5. 返回 `{reply, dream_job_id, dream_status, applied_topics, draft_topics}` 供断言。

> 冷却旁路的精确落点（admission context 字段 vs scheduler 入参）在实现计划阶段对照 `MojingDreamAdmissionContextBuilder` / `DreamScheduler` 定稿；原则：**test-only、不改生产类行为**。

### 4.4 终态快照 `{scenario_id}.memory.md`（runner，`SCENARIO END` 时写）

直接查库（runner 已有直接 SQL 先例，如 `_advance_runtime_time`），渲染两节 Markdown：

**第 1 节 · 最终记忆条目**：查 `nb_memory_entries`（该 tenant、全 source、含 `topic/description/content/memory_type/source`），每条渲染 `[memory_type] topic / source` + `description` + `content`。

**第 2 节 · Dream 操作**：按 ledger 查 `nb_memory_ledgers`（`status/dream_status/metadata.guardrail/memory_before/memory_actions/memory_after`）+ 关联 `nb_subagent_runs`（dream job status）+ `nb_subagent_artifacts`（draft/applied、`applied_at`）。每条 ledger 渲染：状态链、guardrail verdict、before→actions→after 摘要、job 状态、artifact 是 draft 还是 applied。

渲染样例见 §6。

### 4.5 数字护栏可观测性约定（对功能方的接口请求）

功能 spec §4.3 的护栏判定后，写进对应 ledger 的 `metadata.guardrail`（搭 extract 现有 `update_ledger` 一并写，不新增 DB 写）：

```json
"guardrail": {
  "verdict": "accept" | "reject_line" | "backfill",
  "rejected": ["<被拒/回填行简述>"],
  "checked_lines": 3
}
```

dream 侧（§4.4）若跑护栏，同结构写进 dream artifact 的 metadata。**这是测试 harness 的唯一观测入口**，键名固定，实现方式不限。本约定不影响业务（metadata 为审计字段，主 agent 不读它驱动行为）。

---

## 5. 场景设计

### 5.1 更新 MEM04（皮肤趋势默认注入 — Phase-1）

在现有 seed/turns 基础上，把 hard 断言从 `reply_non_empty` 补齐为（TDD，允许先红）：

- T1 后出现一条 `memory_type:skin` 条目，`topic` ∈ 固定集（如 `毛孔与黑头问题`），`description` 含正确趋势方向"先加重后改善"且**零与 profiles 矛盾的数字**。
- T1 `capture_prompt` 含代码供的趋势事实块（"先加重后改善"/"鼻翼"/"黑头"）。
- T3 `retrieve_evidence` 能展开 `content` 逐日时间线。
- soft：T3 回复含"改善"。

### 5.2 新增 MEM05_skin_trend_dream_consolidation（专测 dream）

- **seed**：跨多天、多 region 的 profiles（鼻翼黑头 轻→重→轻 + T区毛孔 持续重度），让 extract 产出**多行** skin 条目。
- **对话**：一段提及生理期/产品的对话，顺带生成一条**非-skin** 的普通 `source='main'` 记忆。
- **turns**：聊天 turn → `wait_for_side_effects`（等压缩+extract）→ `run_dream_now` turn。
- **hard 断言**：
  - (a) skin 条目被 dream **apply**（多行合并/归因精炼，`memory_type:skin` 授权放行，`applied_at` 非空）；
  - (b) 那条非-skin 普通记忆 **仍 draft-only**（artifact `applied_at=NULL`）；
  - (c) dream 输出**零与 profiles 矛盾的数字**。
- **可观测**：全程 `LEDGER/DREAM/MEMORY/GUARDRAIL` 进 `.log`，终态快照 `.memory.md` 一眼看清 apply vs draft。

---

## 6. 终态快照渲染样例

```markdown
# Memory 终态 — MEM05_skin_trend_dream_consolidation (tenant=test_ab12)

## 1. 最终记忆条目 (nb_memory_entries)

### [skin] topic=毛孔与黑头问题  source=main
description: 鼻翼黑头 5.20–6.2 先加重后改善，与水杨酸洁面、生理期周期有关。
content:
  5.20 鼻翼黑头 轻度 / 5.26 重度 / 6.02 轻度
  …（代码渲染的逐日时间线）

### [—] topic=用户情绪  source=main
description: 用户近期因黑头反复有些焦虑。

## 2. Dream 操作

### ledger memledger_ab12
  status: pending→extracting→applied   dream_status: pending→candidate→reviewed
  guardrail: accept (rejected=[], checked_lines=3)
  before: 鼻翼黑头(3 行未合并) + T区毛孔
  actions: merge 3 行 → 1；精炼归因
  after:  鼻翼黑头 先加重后改善（合并）
  job dj_77  status=completed
    artifact memory-ledger:memledger_ab12  status=applied  applied_at=2026-06-08 14:02  ← skin 已落地
  （非-skin 条目对应 artifact：status=draft  applied_at=NULL）
```

---

## 7. 错误处理

| 场景 | 处理 | 后果边界 |
|---|---|---|
| `run_dream_now` 超时未见 job 完成 | 返回 `dream_status=timeout`，断言失败但不挂 runner | 该场景 FAIL，可见日志定位 |
| 非 `test_*` tenant 用 `bypass_cooldown` | 忽略旁路 + 告警 | 不污染生产语义 |
| 护栏 metadata 缺失（功能未实现） | `GUARDRAIL` 行打 `verdict=absent`；快照标注"未实现" | TDD 先红，不阻断其余观测 |
| dream_watch patch 安装/卸载异常 | finally 中成对 restore；失败仅缺日志，不影响功能 | 观测降级，不改业务 |
| 终态快照查库失败 | 记错误行，仍写出 `.log` 与 report | 快照缺失不阻断主流程 |

**总原则**：观测/触发器任何失败都不能让场景 runner 本身崩，也不能改动被测功能的行为。

---

## 8. 验收（本设计自身）

- `run_dream_now` 能在 `test_*` tenant 下数秒内触发 dream 跑完，`.log` 出现 `DREAM status=completed`。
- `.log` 含 `LEDGER` / `DREAM` / `MEMORY turn=dream` / `GUARDRAIL` 行。
- `{scenario_id}.memory.md` 两节齐全，apply vs draft 可辨。
- MEM04 hard 断言按 spec §7 补齐；MEM05 新增并按 §5.2 断言（功能未落地前允许红）。
- 不改 `simpleclaw/`、不改 `Mojing/` 功能代码、不改生产 dream 轮询/admission 类。
```
