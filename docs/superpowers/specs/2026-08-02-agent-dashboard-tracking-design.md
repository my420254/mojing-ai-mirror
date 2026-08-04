# Agent 工具使用看板真实数据接入设计

> 状态：已完成对话评审，待书面审核
> 日期：2026-08-02
> 代码仓：`E:\mojing_agent`、`ZZzz0214/pre-look`

## 1. 背景与目标

pre-look 首页已有“Agent 工具使用分析”页面，但真实 Agent 数据源尚未接入。页面需要基于小程序用户的真实对话和工具调用，展示图片分析、肌肤日记、深度分析报告、护肤柜以及“有对话、无工具调用”五类指标。

本设计复用现有数据链路：HotGo 已保存小程序聊天消息，并把相同的 `user_id`、`session_id` 和 `message_id` 传给 Mojing Agent；Mojing Agent 已把工具调用写入 `agent.agent_tool_invocations`。新增一个稳定的消息关联字段后，pre-look 可以在同一 PostgreSQL 数据库中准确关联一次用户消息及其工具调用。

## 2. 范围与非目标

### 2.1 范围

- 只统计 App 聊天端发起的用户消息，不统计硬件魔镜端语音对话。
- 为主 Agent 工具调用持久化来源用户消息 ID。
- 在 pre-look 后端读取原始聊天消息和工具调用，并在 Go 中统一计算指标。
- 将 pre-look 首页从“数据源未接入”切换为真实接口驱动。
- 支持今日、本周、本月、用户查询和当前结果 CSV 导出。

### 2.2 非目标

- 不采集、查询或返回聊天正文。
- 不修改任何 Agent 工具的业务执行行为。
- 不为旧工具调用推测或伪造来源消息 ID。
- 不统计模型性能、Token、延迟、Dream 或后台内部工具。
- 不新增 HotGo 统计上传接口或统计事件表。
- 第一期不统计硬件魔镜端 Agent 使用行为。

## 3. 架构与仓库职责

```text
小程序用户发送消息
  -> HotGo 写 backend.chat_messages
       user_id / device_id / session_id / message_id / created_at
  -> HotGo 调用 Mojing Agent，并传递同一个 message_id
  -> Mojing Agent 写 agent.agent_tool_invocations
       tool_name / status / created_at / source_message_id
  -> pre-look 后端按 message_id 关联两张表，在 Go 中计算
  -> pre-look 前端展示真实指标、趋势、时段和用户设备明细
```

### 3.1 HotGo

HotGo 不需要代码修改。当前实现已经：

- 把小程序用户消息写入 `backend.chat_messages`；
- 通过 `backend.chat_sessions.session_type` 区分 `hardware_dialogue` 与 App 会话；
- 调用 Agent 时传递 `tenant_key`、`session_id`、`message_id` 和 `prompt_surface=app`；
- 与 Agent 按现有部署配置使用 PostgreSQL 数据库 `Mojing`。

部署时仍需确认 HotGo、Agent 和 pre-look 的数据库连接指向同一个实际 PostgreSQL 实例。

### 3.2 Mojing Agent

Agent 负责给每次主 Agent 工具调用补充 `source_message_id`。该字段直接使用 HotGo 传入的用户消息 `message_id`，不从时间窗口或对话正文推测。

Agent 继续使用现有 `PostgresToolInvocationRepository` 和非阻塞记录语义：统计记录失败可以写日志，但不能让正常工具调用或用户对话失败。

### 3.3 pre-look

pre-look 后端直接读取同一数据库中的：

- `backend.chat_messages`
- `backend.chat_sessions`
- `backend.users`
- `backend.devices`
- `agent.agent_tool_invocations`

Repository 只按时间范围和可选用户条件读取必要元数据；Service 在 Go 中完成五类指标、趋势、时段和用户设备聚合。前端只消费统计接口，不直接访问数据库。

## 4. Agent 数据模型变更

在 `agent.agent_tool_invocations` 增加可空字段：

```sql
ALTER TABLE IF EXISTS agent.agent_tool_invocations
ADD COLUMN IF NOT EXISTS source_message_id text;

CREATE INDEX IF NOT EXISTS idx_agent_tool_invocations_source_message
ON agent.agent_tool_invocations (source_message_id, created_at)
WHERE deleted = false AND source_message_id IS NOT NULL;
```

字段保持可空是为了兼容上线前的历史记录和没有用户消息来源的后台任务。`ToolInvocationRecord`、INSERT 语句和查询列同步增加该字段。

每个 App 用户回合开始时，`SessionStore` 将 `message_id` 统一绑定到该回合所有主 Agent 工具实例。`ToolExecutionRuntime` 创建 `ToolInvocationRecord` 时从统一上下文读取它，因此无需逐个修改所有业务工具。

## 5. 指标口径

统计时间统一使用 `Asia/Shanghai`。异步工具状态为 `submitted`、同步工具状态为 `succeeded` 时才计入四类成功调用。

| 看板指标 | 工具名 | 计数规则 |
|---|---|---|
| 图片分析 | `analyze_image` | `status='submitted'` 的每个调用计 1 次 |
| 肌肤日记 | `notify_skin_diary_chat` | 询问、解读、生成或刷新成功转交均计 1 次；内部 `generate_skin_diary` 不重复计数 |
| 深度分析报告 | `deep_report_chat` | `chat` 和 `handoff` 两种 intent 成功提交均计 1 次 |
| 护肤柜 | `lookup_skincare_cabinet_product_status`、`list_skincare_cabinet_products`、`research_skincare_product`、`confirm_skincare_cabinet_record` | 每个 `succeeded` 或 `submitted` 调用计 1 次；同一回合调用两个工具计 2 次 |
| 有对话、无工具调用 | 不限定工具名 | 一条 App 用户消息不存在任何关联工具调用时计 1 个用户回合 |

`failed`、`blocked`、`deduped` 和未完成的 `running` 不计入四类成功调用。但是只要该消息存在任何工具调用记录，无论工具名或状态，都不属于“无工具对话”。天气查询、设备控制等未在四类中展示的工具同样遵守这一规则。

## 6. 小程序消息范围

一条可统计的对话回合同时满足：

- `backend.chat_messages.sender_type = 'user'`；
- 消息和会话均未删除；
- 关联 `backend.chat_sessions.session_type <> 'hardware_dialogue'`；
- 存在非空 `message_id`。

工具调用按 `source_message_id = chat_messages.message_id` 关联，并额外校验 `tenant_key/user_id` 一致，防止异常数据跨用户串联。

四类工具调用使用工具记录的 `created_at` 判断所属周期；无工具对话使用用户消息的 `created_at` 判断所属周期。这样即使工具调用恰好跨过零点，也会进入实际发生的时间桶，同时原用户消息仍会因存在关联工具记录而不被误判成无工具对话。

## 7. API 设计

新增接口：

```http
POST /api/v1/dashboard/agent-tools
Content-Type: application/json

{"period":"day|week|month","query":"<可选的用户ID或完整手机号>"}
```

- `period` 默认 `week`。
- `query` 可选，只接受完整用户 UUID 或完整手机号；完整手机号放在 JSON 请求体中，不进入 URL 和访问日志。它只筛选用户设备明细，不改变全局核心指标、趋势和时段。输出手机号始终脱敏。
- 接口沿用现有 `DASHBOARD_QUERY_ENABLED` 开关和本地/测试版无鉴权约束。
- 日、周、月均按北京时间自然周期：自然周从周一开始。

响应包含：

```json
{
  "period": {
    "kind": "week",
    "start_at": "2026-07-27T00:00:00+08:00",
    "end_at": "2026-08-03T00:00:00+08:00",
    "data_through_at": "2026-08-02T16:30:00+08:00",
    "timezone": "Asia/Shanghai"
  },
  "generated_at": "2026-08-02T16:30:00+08:00",
  "summary": {
    "image": {"count": 0, "previous_count": 0, "change_rate": null},
    "diary": {"count": 0, "previous_count": 0, "change_rate": null},
    "report": {"count": 0, "previous_count": 0, "change_rate": null},
    "cabinet": {"count": 0, "previous_count": 0, "change_rate": null},
    "chat": {"count": 0, "previous_count": 0, "change_rate": null}
  },
  "trend": [],
  "usage_hours": [],
  "users": []
}
```

`change_rate` 在上一周期为 0 时返回 `null`，页面显示“暂无同比”，不制造无限百分比。

## 8. 聚合规则

### 8.1 时间周期

- 今日：北京时间 00:00 至下一日 00:00；趋势按小时。
- 本周：本周一 00:00 至下周一 00:00；趋势按天。
- 本月：本月 1 日 00:00 至下月 1 日 00:00；趋势按自然周片段。
- 当前周期只统计到响应生成时刻 `data_through_at`，不把未来时间桶当成真实零值。
- 上一周期使用紧邻当前周期的同等已过时长：今日对比昨天同一时刻，本周累计对比上周同一时刻，本月累计对比上月对应已过时长；若上月更短则截止到上月末。
- 使用时段按北京时间每 3 小时一个区间聚合。

### 8.2 用户设备明细

- 按 `(user_id, device_id)` 聚合；同一用户使用多台设备时分成多行。
- `device_id` 为空时保留一行并显示“未关联设备”。
- 无查询条件时按五类计数合计降序返回前 50 行，最近活跃时间作为次排序条件。
- 查询用户时只筛选明细表，返回该用户在当前周期内的全部设备行；页面全局卡片、趋势和时段继续表示全部用户。
- 明细返回用户 ID、脱敏手机号、设备代码、五类次数、合计和最近活跃时间。

### 8.3 导出

CSV 由前端基于当前接口响应生成，只导出当前周期和当前查询结果。导出内容不包含完整手机号、聊天正文或工具输入输出。

## 9. 前端状态

首页默认加载本周数据。切换日/周/月或提交用户查询时重新请求接口。

- 加载中：显示稳定的加载占位，不保留上一个周期数字冒充当前结果。
- 成功且计数为 0：卡片显示 `0`，图表和表格显示“暂无数据”。
- 接口请求失败：显示“加载失败”和重试入口。
- 后端开关未启用或接口不存在：显示“数据源未接入”。
- 成功：恢复真实核心指标、趋势、使用时段、横向对比、用户设备表和 CSV 导出。

任何状态都不得回退到演示数据。

## 10. 错误处理与隐私

- Agent schema 迁移使用幂等 `ADD COLUMN IF NOT EXISTS` 和 `CREATE INDEX IF NOT EXISTS`。
- Agent 工具调用记录失败只记日志，保持现有非阻塞语义。
- pre-look 数据库读取或计算失败时返回统一服务错误，不返回 SQL、DSN 或内部堆栈。
- 用户查询无匹配结果时返回正常空结果，不泄露其他用户信息。
- 统计查询不选择 `chat_messages.content`、`input_json` 或 `output_summary`。
- 重复 `invocation_id` 继续由现有唯一键和 upsert 保证幂等。

## 11. 历史数据与部署顺序

旧工具调用没有稳定的来源消息 ID，不能通过时间窗口可靠回填。旧记录保留，但不会进入需要消息关联的 App 看板统计。看板从新版 Agent 上线后开始积累准确数据。

部署顺序：

1. 部署新版 Mojing Agent，执行兼容迁移并开始写 `source_message_id`。
2. 部署 pre-look 后端并启用 Agent 查询接口。
3. 发布 pre-look 前端真实数据页面。

若 pre-look 后端在 Agent 迁移前启动，接口应报告数据源不可用，不能展示模拟数据。

## 12. 测试策略

### 12.1 Mojing Agent

- `ToolInvocationRecord` 能携带 `source_message_id`。
- 主 Agent 每轮上下文会给所有工具统一绑定 `message_id`，包括本身不声明该字段的工具。
- Repository INSERT/UPSERT 正确写入字段。
- 兼容迁移可重复执行。
- 记录失败不影响工具原有返回结果。

### 12.2 pre-look 后端

- 五类工具映射与 `submitted/succeeded` 状态规则。
- `failed/blocked/deduped/running` 不计成功调用，但排除无工具回合。
- 硬件会话不进入统计。
- 日、周、月边界和 Asia/Shanghai 夏令时无关时区行为。
- 当前周期、上一周期和上一周期为 0 的变化率。
- 用户多设备、无设备、前 50 排序和完整用户查询。
- 空数据、无匹配用户、数据库错误和开关关闭。
- HTTP JSON 请求、参数校验及响应结构。

### 12.3 pre-look 前端

- 默认本周请求及周期切换。
- 加载、成功、空数据、失败、未接入状态。
- 查询、清除查询和 CSV 导出。
- 页面不包含模拟用户、模拟趋势或模拟指标。

## 13. PR 组织

- `E:\mojing_agent`：从 `main` 新建 `codex/agent-dashboard-tracking`，提交来源消息关联字段、迁移和测试，创建独立 PR。
- pre-look 后端：继续在现有查询接口 PR #1 中补充 Agent 统计接口。
- pre-look 前端：继续在现有 Agent 数据源未接入 PR #2 中接入真实接口和页面状态。
- HotGo：不创建 PR。

## 14. 验收标准

构造三条 App 用户消息和一条硬件用户消息：

1. App 消息 A 成功调用 `analyze_image`；
2. App 消息 B 成功调用两个护肤柜工具；
3. App 消息 C 没有任何工具调用；
4. 硬件消息 D 成功调用 `analyze_image`。

在包含这些消息的周期内，看板必须得到：图片分析 1、护肤柜 2、无工具对话 1；硬件消息 D 不进入任何指标。用户设备明细、趋势、时段和 CSV 与相同口径一致，页面无任何演示数据。
