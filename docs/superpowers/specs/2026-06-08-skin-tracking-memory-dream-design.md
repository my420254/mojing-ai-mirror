# 皮肤追踪 memory + dream 设计

> 状态：已评审，实现进行中 ｜ 日期：2026-06-08
> **实现期数据核实修正（2026-06-08）**：查 993 条真实 `nb_tenant_skin_profiles` 后，本设计 §1.1/§4.1/§7 关于"原始三档 severity 0–3"的假设**不成立**——真实 `signals_json[].severity` 只有 `轻度`/`重度`/`null`（无中度），且约 1/3 为 null；`severityLevel` 恒为 null。故趋势按**两档**实现（轻→1、重→2、null→跳过），方向用两档端点模型（持续轻度/持续重度/先加重后改善/加重/改善/先改善后反复），并兼容第二种 `{code, regions[list]}` schema。详见计划 Task 3/4 与 commit b899ece。
> 基线：**仅以已落地代码为依据**。此前 `docs/skin-memory-design.md`（SkinMemory 子系统 v0.1）与 `docs/superpowers/specs/2026-06-05-memory-dreaming-design.md` 两份设计稿、以及更早的"皮肤追踪 memory 融合方案"收敛记录，**均已作废**，本设计不引用其中任何结论。
> rao133 已建成的 memory ledger + dream runtime（generic：`simpleclaw/memory`、`simpleclaw/dream`；Mojing：`Mojing/dream`、`Mojing/runtime/dream_monitor.py`、`Mojing/storage/memory_ledger_repo.py`、`dream_repo.py`）原样复用，本设计**不改动 generic 框架**。

---

## 1. 背景与目标

### 1.1 现状（代码事实）

- **皮肤原始数据已纵向留存**：每张用户上传的脸部照片经外部分析服务（n8n/Java webhook）**插入一行** `nb_tenant_skin_profiles`，含 `signals_json`（`[{signalCode, severity, severityLevel, locationText, careSuggestion}]`）、`skin_attribute_json`、`overall_state`。历史行全部保留（`skin_profile_repo.py` 的 `get_latest` 用 `ORDER BY created_at DESC LIMIT 1`，底下是多行）。**缺**的只是"按时间范围读多行"的读法与趋势计算。
- **对话记忆机制成熟**：上下文压缩到阈值 → `memory_extract`（lite 模型）对掉出窗口的对话做 create/append/update/merge，写入 `nb_memory_entries`（`source='main'`）。每次抽取落一条 `nb_memory_ledgers`。主 agent 每轮把 `# Memory` 索引（topic—description）默认注入 context，正文靠 `retrieve_evidence` 打开。
- **dream runtime 是"审查→草稿"机器**：`MemoryLedgerDreamMonitor` 轮询 ledger → 经 admission（session 忙/冷却/scope 冲突就拒）→ `MojingDreamSubagentRunner` 只读审查 → 产出 **draft artifact**。对 `source='main'` 刻意 **draft-only、从不 apply**（写工具被 `allow_mutation` + signal `write_assets` 双重锁死），这是对话记忆的安全设计。
- **关键校验**：主 agent 默认注入写死读 `source="main"`（`main_agent.py:156`、`container.py:293`）；子 agent 各有自己的 `memory_source()` 分区。⟹ 任何**非 `source='main'`** 的记忆，主 agent 默认注入都看不到，只能工具召回。

### 1.2 目标

让主 agent 在普通聊天里**默认就知道用户的皮肤趋势**（如"鼻翼黑头近半月先加重后改善"），并能在被追问时展开逐日时间线。第一消费方 = **主 agent 趋势问答**。

### 1.3 非目标（第一期明确不做）

- 不新建独立 source、不新建原始观察表、不新建图片事件写入路径、不新建触发器。
- 不新建结构化生活/生理事件采集管道（归因输入取自现有对话记忆+日记）。
- 不做 `skin_trend` 任意范围查询工具（列为二期可选）。
- 不改 generic 的 `simpleclaw/` 框架；不改对话记忆对 `source='main'` 的 draft-only 安全姿态。

---

## 2. 核心决策（已锁定）

| # | 决策 | 理由 |
|---|---|---|
| D1 | 第一消费方 = 主 agent 趋势问答 | 同步读；决定皮肤记忆必须**默认注入**而非仅工具可达 |
| D2 | 皮肤趋势记忆 = `source='main'` + 内容头标 `memory_type: skin`，**不是** `source='skin'` | `source='skin'` 会被主 agent 默认注入（写死 `source='main'`）排除，沦为仅工具召回，与 D1 相悖 |
| D3 | 不新建原始表，复用 `nb_tenant_skin_profiles` + 新增范围读 + 代码趋势计算器 | profiles 已累积全部历史行，新建表是冗余 |
| D4 | 更新触发 = 现有 memory 生命周期（`memory_extract` 压缩触发 + dream 空闲），**无图片事件写路径** | 皮肤记忆既是普通 main 记忆，天生被现有机制更新；图片触发会另起一套且与"骑现有轨道"相悖 |
| D5 | `memory_extract` 主写、`dream` 只优化 | 新鲜度高（每次压缩即更）；dream（pro）做高质量合并/归因兜底 |
| D6 | **代码兑数字**：代码从 profiles 算趋势事实喂进 prompt + 代码校验输出数字；LLM 只组织叙事与归因 | LLM 直接出数会漂、难回归；severity 在 profiles 里本就是结构化真值 |
| D7 | dream 的 apply 按 `memory_type:skin` 授权（非按 source） | 既让 dream 能真正落地皮肤记忆优化，又保住对话记忆的 draft-only 安全；skin 条目从 profiles 可重算，写坏重跑即回 |
| D8 | 归因只给共现关联（"与…有关"），禁因果/医疗断言，低 confidence 不写 | 合规；注入 `compliance.md`（机制已有） |

---

## 3. 架构与数据流

```
                       ┌──────────────── 已有，不改 ────────────────┐
用户传照片 ─► 外部分析 ─► nb_tenant_skin_profiles（每图一行，历史全留）
                       └────────────────────┬───────────────────────┘
                                            │ (新增) list_profiles_in_range + 趋势计算器(代码)
                                            ▼
聊天到压缩阈值 ─► memory_extract(lite，主写) ──喂入── 代码算的 profiles 趋势事实块
                       │  create/update/merge 带 memory_type:skin 的 main 记忆
                       │  └─► 数字护栏：校验输出数字 == profiles 趋势，矛盾则拒该行/回填
                       ▼
              nb_memory_entries (source='main', memory_type:skin)
                       │  topic=问题主题组 / description=趋势事实+归因 / content=逐日时间线
                       ├─► 默认注入：# Memory 索引每轮可见 description（skin 条目置顶保底）
                       └─► retrieve_evidence 打开 content（时间线）
                       ▲
空闲 ─► dream(pro，只优化) ── 读 profiles 趋势 + 对话记忆 + 日记
                          → 合并多行 / 精炼归因 / 收敛矛盾
                          → apply（仅授权 memory_type:skin 条目）
```

**两个写入者，分时分工**：
- `memory_extract`：压缩一触发就用代码供的趋势事实**当场创建/更新** skin 条目（趋势数字当场新鲜，不等 dream）。
- `dream`：空闲时做高质量后处理（合并、归因、收敛），apply 范围限 `memory_type:skin`。

---

## 4. 组件设计

### 4.1 profiles 范围读 + 趋势计算器（代码，`Mojing/`）

- **`SkinProfileRepository.list_profiles_in_range(tenant_key, start, end)`**（新增，`Mojing/storage/skin_profile_repo.py`）：按 `created_at` 范围返回多行 profile（含 `signals_json`、`created_at`）。是现有仓库唯一缺的读法。
- **趋势计算器**（新增模块，`Mojing/agent/skin_trend.py` 或同级）：纯函数，输入 profiles 多行，输出每 `(concern_code, region_code)` 的：
  - 逐日/逐 slot severity 序列（保留**原始三档** 0–3；`skin_profile_sync.py` 现有把中度折叠为重度的逻辑是 USER.md 展示层的有损操作，趋势计算**不沿用**，折叠只发生在渲染层——实现时核实该折叠位置）；
  - 方向（先加重后改善 / 持续无变化 / 缓降 等，基于序列与 7 日滑动均值）；
  - 窗口（首尾 business_date）、coverage（有效天数÷窗口天数）。
  - 复用 `Mojing/utils/skin_diary_time.py` 的 04:00 边界 + slot 语义。
- **concern→主题映射**：固定小表（如 `毛孔与黑头问题`、`痘痘炎症`、`泛红敏感`、`色斑暗沉`），从 `signalCode` 词表导出，code 分配 topic；LLM 不许新造 topic。

### 4.2 memory_extract 改造（主写，`Mojing/agent/memory_extract.py`）

- 抽取前，代码调趋势计算器，把"当前皮肤趋势事实"渲染成一个 context 块**喂进 extract prompt**（即使本次掉出窗口的对话与皮肤无关，趋势事实也来自 profiles，照样可刷新 skin 条目）。
- `compression_memory.md`（或新增 skin 分节）加指令：维护一条/数条 `memory_type:skin` 条目——`topic` 取代码给的主题、`description` 的趋势骨架照抄代码供的事实、归因半句由对话证据补、`content` 放代码渲染的时间线。
- **优化（可选）**：dirty 检查——profiles 自上次 skin 条目更新后无新行则跳过 skin 刷新，省 prompt。
- 归因素材：从掉出窗口的对话里识别产品/生理期/护肤习惯提及。

### 4.3 数字护栏（代码层，不靠 prompt 自觉）

- extract/dream 输出落库前，代码从 `description` 抽取 severity 词（轻/中/重度）、日期/窗口、方向 token，与代码趋势事实比对。
- 矛盾 → **拒该行、回退到代码骨架**（保留 LLM 的归因半句若不含矛盾数字）。
- 计入审计（复用 ledger / dream artifact 的 metadata）。

### 4.4 dream 皮肤优化 + 授权 apply（`Mojing/dream/`）

- 触发沿用现有 `MemoryLedgerDreamMonitor` → admission（空闲门控天然复用）。
- runner 读 profiles 趋势 + `source='main'` 对话记忆 + 日记 → 对 `memory_type:skin` 条目：合并多行、精炼归因、收敛矛盾。
- **apply 授权改造**：现有 `UpsertMemoryEntryTool` 的 mutation 闸门，从"仅测试租户"扩成"**对 `memory_type:skin` 目标条目放行**"；对其余 `source='main'` 条目保持 draft-only。保留 ledger before 快照。
- dream 输出同样过 §4.3 数字护栏。

### 4.5 注入（`Mojing/context/providers.py` / memory provider）

- 现有 memory provider 读 `source='main'` 不变；新增逻辑：把 `memory_type:skin` 条目在 `# Memory` 索引里**置顶/保底**，确保不被对话记忆挤出 top_k=20。
- 不另起 `# 皮肤趋势记忆` 小节——皮肤趋势就是 `# Memory` 里的普通条目。

### 4.6 条目形状（契约）

```
memory_type: skin
topic: 毛孔与黑头问题
description:
  鼻翼黑头 5.20-6.2 先加重后改善〔代码供数〕，与水杨酸洁面、生理期周期、护肤习惯有关〔LLM 归因〕。
  T区毛孔粗大 5.20-6.2 持续重度无变化〔代码供数〕。
  脸颊毛孔 5.20-6.2 持续轻度无变化〔代码供数〕。
content:
  <代码从 profiles 渲染的逐日/逐 slot severity 时间线，撑起 description 每一行；可治理（可整体重算）>
```

- `topic`：代码分配的问题主题组（固定集）。
- `description`：进 `# Memory` 索引、默认注入可见。趋势事实由代码供数，归因半句由 LLM 补。
- `content`：retrieve_evidence 打开；代码维护，可从 profiles 整体重算。

---

## 5. 边界

`simpleclaw/` **零皮肤逻辑**。新增/改动全在 `Mojing/`：
- `Mojing/storage/skin_profile_repo.py`：`list_profiles_in_range`
- `Mojing/agent/skin_trend.py`（新）：趋势计算器 + concern→主题映射
- `Mojing/agent/memory_extract.py`：喂趋势事实块 + skin 维护 + 调数字护栏
- `Mojing/dream/`：skin 优化 + `memory_type:skin` apply 授权
- `Mojing/context/providers.py`：skin 条目注入置顶
- `Mojing/workspace/compression_memory.md`（+ dream prompt）：skin 维护指令 + 合规
- generic 的 `memory_extract`/dream/ledger 框架、`UpsertMemoryEntryTool`、`retrieve_evidence` 原样复用。

---

## 6. 错误处理

| 场景 | 处理 | 后果边界 |
|---|---|---|
| 数字护栏拦截 | 拒该行、回退代码骨架 | 宁可少叙事，不写错数字 |
| profiles 读/趋势计算失败 | 跳过本次 skin 刷新，对话记忆抽取照常 | 皮肤记忆短暂陈旧，不阻断主链 |
| dream 失败 | 不影响 extract 已写的真值 | draft/优化丢一轮，下次重来 |
| LLM 新造 topic / 越界 | 代码拒绝非固定集 topic | topic 始终可控 |

**总原则**：任何皮肤逻辑失败都不能让对话记忆比"没有皮肤追踪"更糟。

---

## 7. 测试与验收

惯例：`unittest.IsolatedAsyncioTestCase` + mock repo，无 MySQL（见 `CLAUDE.md`）。

**单元**：
- 趋势计算器：构造已知 severity 序列 → 方向/窗口/coverage 正确；严格三档不折叠。
- 数字护栏：注入与 profiles 矛盾的 description → 该行被拒/回填；归因半句保留。
- concern→主题映射：未知 signalCode 兜底；topic 不出固定集。
- 注入置顶：对话记忆条目多于 20 时 skin 条目仍在索引内。
- dream apply 授权：`memory_type:skin` 条目可写；普通 `source='main'` 条目仍 draft-only。

**E2E（in-process，`script/runner/` + `script/scenarios/`）**：
- 构造 N 天已知趋势的 profiles + 一段提及产品/生理期的对话 → 触发压缩后：
  - skin 条目出现，`description` 趋势事实正确、注入可见；
  - `retrieve_evidence` 可展开 `content` 时间线；
  - 归因正确且 **零与 profiles 矛盾的数字**；
  - dream 跑后多行被正确合并、归因精炼。

---

## 8. 开放问题 / 二期

1. **`skin_trend` 工具**：注入的 content 是固定窗口投影，任意范围/精确 coverage 的追问留二期加查询工具（届时直接读 profiles 算）。
2. **结构化归因采集**：若"读对话记忆找共现"召回不足，二期再考虑轻量抽取产品/生理期/习惯结构化事件。
3. **content 长度治理**：长期时间线增长后的截断/降采样策略（先靠 dream 治理，必要时代码降采样）。
