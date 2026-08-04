# Agent Dashboard Tracking Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Connect the pre-look Agent dashboard to real App chat turns and Mojing Agent tool invocation data.

**Architecture:** HotGo remains unchanged and continues to persist App messages and forward their `message_id`. Mojing Agent stores that ID as `source_message_id` on every main-agent invocation. pre-look reads both PostgreSQL schemas, computes the approved metrics in Go, and serves them through a same-origin frontend proxy.

**Tech Stack:** Python 3.11+, unittest, asyncpg, Go 1.24, pgx v5, React 19, TypeScript 5.9, Vinext/Cloudflare Worker, Node test runner, JSDOM.

## Global Constraints

- Agent source repository is exactly `E:\mojing_agent`; do not use `E:\Dirty Work\mojing_agent`.
- Count App chat turns only; exclude `backend.chat_sessions.session_type='hardware_dialogue'`.
- Do not read or return chat content, tool inputs, or tool outputs.
- Count successful asynchronous calls as `submitted` and successful synchronous calls as `succeeded`.
- Never show demo data when the source is unavailable, empty, or failed.
- HotGo code is out of scope because it already stores and forwards `message_id`.
- Historical invocations without `source_message_id` are not backfilled.
- All dashboard time boundaries use `Asia/Shanghai`.
- Existing local/test dashboard query APIs remain gated by `DASHBOARD_QUERY_ENABLED=true` and remain unsuitable for public exposure without authentication.

---

### Task 1: Bind the App message ID to every main-agent tool invocation

**Files:**
- Modify: `E:\mojing_agent\simpleclaw\tools\invocation.py`
- Modify: `E:\mojing_agent\simpleclaw\tools\execution_runtime.py`
- Modify: `E:\mojing_agent\Mojing\storage\session_store.py`
- Modify: `E:\mojing_agent\tests\test_tool_execution_runtime.py`
- Create: `E:\mojing_agent\tests\test_session_store_turn_context.py`

**Interfaces:**
- Consumes: `SessionStore.set_turn_context(session_key, *, tenant_key, query, media, message_id, device_id, device_code, origin_session_key, capture_photo_enabled)` and the per-tool `_message_id` runtime attribute.
- Produces: `ToolInvocationRecord.source_message_id: str | None`, populated for all tools invoked in an App user turn.

- [ ] **Step 1: Write a failing execution-runtime test**

Add an invocation store and assertion to `tests/test_tool_execution_runtime.py`:

```python
class _InvocationStore:
    def __init__(self) -> None:
        self.started = []

    async def record_started(self, record) -> None:
        self.started.append(record)

    async def mark_completed(self, invocation_id, completion) -> None:
        pass


async def test_invocation_record_keeps_source_message_id(self) -> None:
    store = _InvocationStore()
    registry = ToolRegistry(invocation_store=store)
    tool = _ValidatedTool()
    tool._tenant_key = "user-1"
    tool._session_key = "chat-1"
    tool._message_id = "message-1"
    registry.register(tool)

    await registry.execute(ToolCall(id="call-1", name="validated", arguments={"value": "ok"}))

    self.assertEqual(store.started[0].source_message_id, "message-1")
```

- [ ] **Step 2: Run the test and verify RED**

Run:

```powershell
python -m unittest tests.test_tool_execution_runtime.ToolExecutionRuntimeTest.test_invocation_record_keeps_source_message_id -v
```

Expected: failure because `ToolInvocationRecord` has no `source_message_id`.

- [ ] **Step 3: Add the source message field to the runtime record**

Add to `ToolInvocationRecord`:

```python
source_message_id: str | None = None
```

Set it in `ToolExecutionRuntime._record_invocation_started`:

```python
source_message_id=_clean_optional_str(ctx.metadata.get("message_id")),
```

- [ ] **Step 4: Run the focused runtime test and verify GREEN**

Run:

```powershell
python -m unittest tests.test_tool_execution_runtime.ToolExecutionRuntimeTest.test_invocation_record_keeps_source_message_id -v
```

Expected: pass.

- [ ] **Step 5: Write a failing SessionStore context test**

Create `tests/test_session_store_turn_context.py` with a tool whose `set_context` deliberately ignores `message_id`, then insert a fake loop into the store:

```python
class _ToolIgnoringMessageID:
    def set_context(self, **kwargs) -> None:
        self.seen_query = kwargs["query"]


def test_set_turn_context_binds_message_id_to_every_tool() -> None:
    tool = _ToolIgnoringMessageID()
    loop = SimpleNamespace(tool_registry=SimpleNamespace(tools=[tool]), context_builder=None)
    store = SessionStore(None, None, None)  # type: ignore[arg-type]
    store._sessions["chat-1"] = loop  # type: ignore[assignment]

    store.set_turn_context("chat-1", tenant_key="user-1", query="hello", message_id="message-1")

    assert tool._message_id == "message-1"
```

- [ ] **Step 6: Run the SessionStore test and verify RED**

Run:

```powershell
python -m unittest tests.test_session_store_turn_context -v
```

Expected: failure because `SessionStore` only passes the keyword to `set_context` and does not bind a common attribute.

- [ ] **Step 7: Bind `_message_id` before tool-specific context handling**

In `SessionStore.set_turn_context`, before `set_context`:

```python
for tool in loop.tool_registry.tools:
    setattr(tool, "_message_id", message_id)
    if hasattr(tool, "set_context"):
        tool.set_context(
            tenant_key=tenant_key,
            session_key=session_key,
            origin_session_key=origin_session_key,
            query=query,
            media=list(media or []),
            message_id=message_id,
            device_id=device_id,
            device_code=device_code,
            capture_photo_enabled=capture_photo_enabled,
            context_builder=loop.context_builder,
        )
```

This preserves every existing tool-specific setter while giving `ToolExecutionRuntime` one uniform source.

- [ ] **Step 8: Run Task 1 tests**

Run:

```powershell
python -m unittest tests.test_tool_execution_runtime tests.test_session_store_turn_context -v
```

Expected: pass.

- [ ] **Step 9: Commit Task 1**

```powershell
git add simpleclaw/tools/invocation.py simpleclaw/tools/execution_runtime.py Mojing/storage/session_store.py tests/test_tool_execution_runtime.py tests/test_session_store_turn_context.py
git commit -m "feat: link tool invocations to user messages"
```

---

### Task 2: Persist and migrate `source_message_id`

**Files:**
- Modify: `E:\mojing_agent\Mojing\storage\postgres_tool_invocation_repo.py`
- Modify: `E:\mojing_agent\Mojing\storage\postgres_database.py`
- Create: `E:\mojing_agent\tests\test_postgres_tool_invocation_repo.py`
- Create: `E:\mojing_agent\tests\test_postgres_database_schema.py`

**Interfaces:**
- Consumes: `ToolInvocationRecord.source_message_id` from Task 1.
- Produces: nullable `agent.agent_tool_invocations.source_message_id` plus index `idx_agent_tool_invocations_source_message`.

- [ ] **Step 1: Write a failing repository test**

Use a fake async connection context to capture `conn.execute` and assert both the column and argument:

```python
record = ToolInvocationRecord(
    invocation_id="inv-1", tenant_key="user-1", session_key="chat-1",
    tool_call_id="call-1", tool_name="analyze_image", tool_category="async_task",
    execution_mode="durable", status="running", source_message_id="message-1",
)
await PostgresToolInvocationRepository(fake_db).record_started(record)
sql, args = fake_db.connection.calls[0]
assert "source_message_id" in sql
assert "message-1" in args
```

- [ ] **Step 2: Run the repository test and verify RED**

Run:

```powershell
python -m unittest tests.test_postgres_tool_invocation_repo -v
```

Expected: failure because INSERT does not include the new column.

- [ ] **Step 3: Update SELECT and INSERT persistence**

Add `source_message_id` to `_SELECT_COLUMNS`, the INSERT column list, VALUES placeholders, execute arguments, and conflict update:

```sql
source_message_id = EXCLUDED.source_message_id
```

- [ ] **Step 4: Run the repository test and verify GREEN**

Run:

```powershell
python -m unittest tests.test_postgres_tool_invocation_repo -v
```

Expected: pass.

- [ ] **Step 5: Write a failing migration test**

Call `ensure_agent_schema` with a missing explicit schema path and a fake database, then inspect all statements:

```python
await ensure_agent_schema(fake_db, sql_path=tmp_path / "missing.sql")
sql = "\n".join(fake_db.statements)
assert "ADD COLUMN IF NOT EXISTS source_message_id text" in sql
assert "idx_agent_tool_invocations_source_message" in sql
```

- [ ] **Step 6: Run the migration test and verify RED**

Run:

```powershell
python -m unittest tests.test_postgres_database_schema -v
```

Expected: failure because compatibility migrations do not add the field or index.

- [ ] **Step 7: Add idempotent compatibility statements**

Append to `_ensure_compat_migrations`:

```python
"ALTER TABLE IF EXISTS agent.agent_tool_invocations ADD COLUMN IF NOT EXISTS source_message_id text",
"""
DO $$
BEGIN
    IF to_regclass('agent.agent_tool_invocations') IS NOT NULL THEN
        CREATE INDEX IF NOT EXISTS idx_agent_tool_invocations_source_message
        ON agent.agent_tool_invocations (source_message_id, created_at)
        WHERE deleted = false AND source_message_id IS NOT NULL;
    END IF;
END $$;
""",
```

- [ ] **Step 8: Run Agent tests and static checks**

Run:

```powershell
python -m unittest tests.test_postgres_tool_invocation_repo tests.test_postgres_database_schema tests.test_tool_execution_runtime tests.test_session_store_turn_context -v
python -m compileall -q Mojing simpleclaw tests
```

Expected: all tests pass; compileall exits 0.

- [ ] **Step 9: Commit Task 2**

```powershell
git add Mojing/storage/postgres_tool_invocation_repo.py Mojing/storage/postgres_database.py tests/test_postgres_tool_invocation_repo.py tests/test_postgres_database_schema.py
git commit -m "feat: persist tool source message ids"
```

---

### Task 3: Add the pre-look Agent statistics API

**Working directory:** `E:\Dirty Work\mojing_agent\write\pre-look-dashboard-query-apis`

**Files:**
- Create: `backend/internal/dashboard/agent_types.go`
- Create: `backend/internal/dashboard/agent_postgres.go`
- Create: `backend/internal/dashboard/agent_service.go`
- Modify: `backend/internal/dashboard/http.go`
- Modify: `backend/internal/dashboard/http_test.go`
- Modify: `backend/internal/dashboard/types.go`
- Modify: `backend/internal/dashboard/service_test.go`
- Create: `backend/internal/dashboard/agent_postgres_test.go`
- Create: `backend/internal/dashboard/agent_service_test.go`
- Create: `backend/internal/dashboard/agent_http_test.go`
- Modify: `backend/README.md`

**Interfaces:**
- Consumes: `backend.chat_messages`, `backend.chat_sessions`, `backend.users`, `backend.devices`, and `agent.agent_tool_invocations.source_message_id`.
- Produces: `Service.AgentTools(context.Context, AgentToolsQuery) (AgentToolsOverview, error)` and `POST /api/v1/dashboard/agent-tools`.

- [ ] **Step 1: Define failing service fixtures and metric assertions**

Create a fake repository fixture with:

```go
turns := []AgentTurn{
    {MessageID: "msg-image", UserID: "user-1", DeviceID: "device-1", CreatedAt: now.Add(-time.Hour)},
    {MessageID: "msg-cabinet", UserID: "user-1", DeviceID: "device-1", CreatedAt: now.Add(-50*time.Minute)},
    {MessageID: "msg-chat", UserID: "user-2", CreatedAt: now.Add(-40*time.Minute)},
}
invocations := []AgentInvocation{
    {InvocationID: "inv-image", SourceMessageID: "msg-image", ToolName: "analyze_image", Status: "submitted", CreatedAt: now.Add(-59*time.Minute)},
    {InvocationID: "inv-lookup", SourceMessageID: "msg-cabinet", ToolName: "lookup_skincare_cabinet_product_status", Status: "succeeded", CreatedAt: now.Add(-49*time.Minute)},
    {InvocationID: "inv-research", SourceMessageID: "msg-cabinet", ToolName: "research_skincare_product", Status: "submitted", CreatedAt: now.Add(-48*time.Minute)},
}
```

Assert `image=1`, `cabinet=2`, `chat=1`, deterministic trend buckets, and user/device totals.

- [ ] **Step 2: Run the service test and verify RED**

Run:

```powershell
go test ./internal/dashboard -run TestAgentTools -v
```

Expected: compile failure because Agent dashboard types and service method do not exist.

- [ ] **Step 3: Define Agent API types and repository records**

Add exact types in `agent_types.go`:

```go
type AgentPeriodKind string
const (
    AgentPeriodDay AgentPeriodKind = "day"
    AgentPeriodWeek AgentPeriodKind = "week"
    AgentPeriodMonth AgentPeriodKind = "month"
)

type AgentToolsQuery struct { Period AgentPeriodKind; UserQuery string }
type AgentTurn struct { MessageID, UserID, Mobile, DeviceID, DeviceCode string; CreatedAt time.Time }
type AgentInvocation struct { InvocationID, SourceMessageID, UserID, Mobile, DeviceID, DeviceCode, ToolName, Status string; CreatedAt time.Time }
type AgentMetric struct { Count int `json:"count"`; PreviousCount int `json:"previous_count"`; ChangeRate *float64 `json:"change_rate"` }
type AgentPeriod struct {
    Kind AgentPeriodKind `json:"kind"`
    StartAt time.Time `json:"start_at"`
    EndAt time.Time `json:"end_at"`
    DataThroughAt time.Time `json:"data_through_at"`
    Timezone string `json:"timezone"`
}
type AgentSummary struct {
    Image AgentMetric `json:"image"`
    Diary AgentMetric `json:"diary"`
    Report AgentMetric `json:"report"`
    Cabinet AgentMetric `json:"cabinet"`
    Chat AgentMetric `json:"chat"`
}
type AgentTrendPoint struct {
    BucketStart time.Time `json:"bucket_start"`
    Image, Diary, Report, Cabinet, Chat int
}
type AgentUsageHour struct {
    HourStart int `json:"hour_start"`
    Image int `json:"image"`
    Diary int `json:"diary"`
    Report int `json:"report"`
    Cabinet int `json:"cabinet"`
    Chat int `json:"chat"`
}
type AgentUserRow struct {
    UserID string `json:"user_id"`
    MobileMasked string `json:"mobile_masked"`
    DeviceID string `json:"device_id"`
    DeviceCode string `json:"device_code"`
    Image int `json:"image"`
    Diary int `json:"diary"`
    Report int `json:"report"`
    Cabinet int `json:"cabinet"`
    Chat int `json:"chat"`
    Total int `json:"total"`
    LastActive time.Time `json:"last_active"`
}
type AgentToolsOverview struct {
    Period AgentPeriod `json:"period"`
    GeneratedAt time.Time `json:"generated_at"`
    Summary AgentSummary `json:"summary"`
    Trend []AgentTrendPoint `json:"trend"`
    UsageHours []AgentUsageHour `json:"usage_hours"`
    Users []AgentUserRow `json:"users"`
}
```

Give every field in `AgentTrendPoint` an explicit snake-case JSON tag (`image`, `diary`, `report`, `cabinet`, `chat`) rather than relying on Go's default field names.

- [ ] **Step 4: Extend the repository interface and existing fake**

Add to `Repository`:

```go
ListAgentTurns(ctx context.Context, startAt, endAt time.Time) ([]AgentTurn, error)
ListAgentInvocations(ctx context.Context, startAt, endAt time.Time) ([]AgentInvocation, error)
```

Add concrete fields and methods to the existing `fakeRepository` in `service_test.go` so current tests continue to compile:

```go
agentTurns []AgentTurn
agentInvocations []AgentInvocation

func (r *fakeRepository) ListAgentTurns(context.Context, time.Time, time.Time) ([]AgentTurn, error) {
    return append([]AgentTurn(nil), r.agentTurns...), nil
}
func (r *fakeRepository) ListAgentInvocations(context.Context, time.Time, time.Time) ([]AgentInvocation, error) {
    return append([]AgentInvocation(nil), r.agentInvocations...), nil
}
```

Add `agentResult`, `agentErr`, and `agentQuery` fields plus this method to the existing `fakeHTTPService` in `http_test.go`:

```go
func (s *fakeHTTPService) AgentTools(_ context.Context, query AgentToolsQuery) (AgentToolsOverview, error) {
    s.agentQuery = query
    return s.agentResult, s.agentErr
}
```

- [ ] **Step 5: Implement minimal Go aggregation**

In `agent_service.go`:

- normalize `day/week/month` using `shanghaiLocation`;
- compute current natural boundary, `data_through_at`, and equal-elapsed previous window;
- load turns and invocations from the previous start through now;
- mark every `SourceMessageID` as having a tool regardless of status;
- count the four approved tool groups only for `submitted/succeeded`;
- count no-tool turns by message occurrence time;
- create hour/day/week trend buckets and three-hour usage buckets;
- group user rows by `(user_id, device_id)` and sort by total descending, then latest activity;
- filter only the user rows when `UserQuery` is present;
- mask mobile before returning and cap unfiltered rows at 50.

Use one mapping function:

```go
func successfulAgentMetric(toolName, status string) string {
    if status != "submitted" && status != "succeeded" { return "" }
    switch toolName {
    case "analyze_image": return "image"
    case "notify_skin_diary_chat": return "diary"
    case "deep_report_chat": return "report"
    case "lookup_skincare_cabinet_product_status", "list_skincare_cabinet_products", "research_skincare_product", "confirm_skincare_cabinet_record":
        return "cabinet"
    default: return ""
    }
}
```

- [ ] **Step 6: Run service tests and verify GREEN**

Run:

```powershell
go test ./internal/dashboard -run TestAgentTools -v
```

Expected: metric, period, trend, usage-hour, grouping, search, and empty-data tests pass.

- [ ] **Step 7: Write failing PostgreSQL repository tests**

Assert query text and scan behavior enforce:

```sql
m.sender_type = 'user'
AND s.session_type <> 'hardware_dialogue'
AND i.source_message_id = m.message_id
AND COALESCE(i.tenant_key, i.user_id) = m.user_id::text
```

The SELECT list must omit `m.content`, `i.input_json`, and `i.output_summary`.

- [ ] **Step 8: Implement PostgreSQL reads**

In `agent_postgres.go`, implement `ListAgentTurns` and `ListAgentInvocations`. Join devices only to return `device_code`; use `COALESCE` for nullable mobile/device fields. Query by occurrence timestamps with inclusive start and exclusive end.

- [ ] **Step 9: Run repository tests and verify GREEN**

Run:

```powershell
go test ./internal/dashboard -run TestPostgresRepository_ListAgent -v
```

Expected: pass.

- [ ] **Step 10: Write failing HTTP tests**

Add tests for:

```text
POST /api/v1/dashboard/agent-tools  body={}
POST /api/v1/dashboard/agent-tools  body={"period":"day"}
POST /api/v1/dashboard/agent-tools  body={"period":"month","query":"13800138000"}
POST /api/v1/dashboard/agent-tools  body={"period":"year"}  -> 400 PERIOD_INVALID
```

Assert the first request defaults to `week`, passes the trimmed query to the service, and returns `{"data": AgentToolsOverview}`.

- [ ] **Step 11: Register and implement the HTTP route**

Extend `queryService`:

```go
AgentTools(context.Context, AgentToolsQuery) (AgentToolsOverview, error)
```

Register:

```go
mux.HandleFunc("POST /api/v1/dashboard/agent-tools", h.agentTools)
```

Decode a size-limited JSON body with unknown fields rejected. Parse only `day`, `week`, or `month`; trim the optional query before calling the service.

- [ ] **Step 12: Run the complete backend test suite**

Run from `backend`:

```powershell
gofmt -w internal/dashboard/agent_types.go internal/dashboard/agent_postgres.go internal/dashboard/agent_service.go internal/dashboard/agent_postgres_test.go internal/dashboard/agent_service_test.go internal/dashboard/agent_http_test.go internal/dashboard/http.go internal/dashboard/types.go internal/dashboard/service_test.go
go test ./...
go build ./cmd/dashboard-api
```

Expected: all tests pass and build succeeds.

- [ ] **Step 13: Document and commit the API**

Update `backend/README.md` with the endpoint, period semantics, enable switch, no-auth warning, and `source_message_id` deployment prerequisite.

```powershell
git add backend/internal/dashboard backend/README.md
git commit -m "feat: add agent dashboard statistics API"
```

---

### Task 4: Connect the pre-look frontend without demo fallbacks

**Working directory:** `E:\Dirty Work\mojing_agent\write\pre-look-agent-dashboard-unavailable`

**Files:**
- Modify: `魔镜数据台前端页面/worker/index.ts`
- Modify: `魔镜数据台前端页面/app/page.tsx`
- Create: `魔镜数据台前端页面/app/agent-dashboard.ts`
- Modify: `魔镜数据台前端页面/tests/rendered-html.test.mjs`
- Create: `魔镜数据台前端页面/.dev.vars.example`
- Modify: `魔镜数据台前端页面/README.md`

**Interfaces:**
- Consumes: backend `POST /api/v1/dashboard/agent-tools` response from Task 3.
- Produces: same-origin browser endpoint `/api/dashboard/agent-tools` and a real-data Agent dashboard.

- [ ] **Step 1: Write failing Worker proxy tests**

Add `DASHBOARD_API_BASE_URL` to the test env and replace `globalThis.fetch` with a capture stub. Assert:

```javascript
const response = await worker.fetch(
  new Request("http://localhost/api/dashboard/agent-tools", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ period: "week" }),
  }),
  { ...env, DASHBOARD_API_BASE_URL: "http://127.0.0.1:8080" },
  ctx,
);
assert.equal(capturedURL, "http://127.0.0.1:8080/api/v1/dashboard/agent-tools");
assert.deepEqual(JSON.parse(capturedBody), { period: "week" });
```

Also assert missing configuration returns `503` with `DATA_SOURCE_NOT_CONFIGURED`, and upstream network failure returns `502` with `DATA_SOURCE_UNAVAILABLE`.

- [ ] **Step 2: Run the frontend tests and verify RED**

Run:

```powershell
pnpm test
```

Expected: failure because the Worker proxy does not exist.

- [ ] **Step 3: Implement the same-origin Worker proxy**

Extend `Env`:

```typescript
DASHBOARD_API_BASE_URL?: string;
```

Intercept only `POST /api/dashboard/agent-tools`, build the upstream URL with `/api/v1/dashboard/agent-tools`, and forward the JSON body with only `Accept` and `Content-Type` headers. Do not proxy arbitrary paths or client headers.

- [ ] **Step 4: Run proxy tests and verify GREEN**

Run:

```powershell
pnpm test
```

Expected: proxy tests pass; dashboard UI tests may still fail until the next steps.

- [ ] **Step 5: Define frontend data contracts and helpers**

In `app/agent-dashboard.ts`, define these data contracts and helpers:

```typescript
export type Period = "day" | "week" | "month";
export type AgentMetricKey = "image" | "diary" | "report" | "cabinet" | "chat";
export interface AgentMetric { count: number; previous_count: number; change_rate: number | null }
export interface AgentTrendPoint { bucket_start: string; image: number; diary: number; report: number; cabinet: number; chat: number }
export interface AgentUsageHour { hour_start: number; image: number; diary: number; report: number; cabinet: number; chat: number }
export interface AgentUserRow {
  user_id: string; mobile_masked: string; device_id: string; device_code: string;
  image: number; diary: number; report: number; cabinet: number; chat: number;
  total: number; last_active: string;
}
export interface AgentDashboardData {
  period: { kind: Period; start_at: string; end_at: string; data_through_at: string; timezone: "Asia/Shanghai" };
  generated_at: string;
  summary: Record<AgentMetricKey, AgentMetric>;
  trend: AgentTrendPoint[];
  usage_hours: AgentUsageHour[];
  users: AgentUserRow[];
}
export async function fetchAgentDashboard(period: Period, query: string, signal?: AbortSignal): Promise<AgentDashboardData>;
export function formatChangeRate(value: number | null): string;
export function buildAgentCsv(data: AgentDashboardData): string;
export function linePath(values: number[], max: number, width: number, height: number): string;
export function formatTrendBucket(value: string, period: Period): string;
```

`fetchAgentDashboard` must distinguish:

```typescript
type AgentLoadErrorCode = "not_configured" | "unavailable" | "request_failed";
```

Map HTTP `404/503` with `DATA_SOURCE_NOT_CONFIGURED` to `not_configured`; map `502` to `unavailable`; map other non-2xx or invalid JSON to `request_failed`.

- [ ] **Step 6: Rewrite dashboard tests around real responses**

Mock `window.fetch` before rendering. Add fixtures with known counts and rows, then assert:

- initial request is `POST /api/dashboard/agent-tools` with `{period:"week"}`;
- real counts, trend, usage hours, masked phone, and device code render;
- clicking 日/月 sends a JSON body containing `period=day/month`;
- submitting a full ID or phone sends it in the JSON `query` field and only changes returned detail rows;
- empty query shows `请输入用户 ID 或手机号` without a request;
- empty success displays `0` and `暂无数据`;
- not configured displays `数据源未接入`;
- 500 displays `加载失败` and a working retry button;
- CSV contains only the current response and no full phone or chat content;
- demo identities `U-8A31`, `13800130821`, and `MJ-D5M12` never appear.

- [ ] **Step 7: Run UI tests and verify RED**

Run:

```powershell
pnpm test
```

Expected: failures because `app/page.tsx` still renders only the unavailable state.

- [ ] **Step 8: Implement the real-data dashboard state machine**

In `app/page.tsx`:

- load `week` on mount with `AbortController`;
- reload on period change or applied user query;
- use explicit `loading | success | empty | unavailable | error` rendering;
- display all five metrics from the response;
- render trend lines, three-hour usage heatmap, comparison bars, and user/device rows from response arrays;
- retain the existing layout and responsive CSS classes;
- expose retry, search, clear, and export commands;
- never retain the previous period's numbers while a new request is loading;
- never import or embed mock metric/user arrays.

- [ ] **Step 9: Run UI tests and verify GREEN**

Run:

```powershell
pnpm test
pnpm lint
```

Expected: tests and lint pass.

- [ ] **Step 10: Document local configuration**

Create `.dev.vars.example`:

```dotenv
DASHBOARD_API_BASE_URL=http://127.0.0.1:8080
```

Update README with backend start prerequisites, copying the example to ignored `.dev.vars`, and the frontend URL. State that production must configure the same Worker variable.

- [ ] **Step 11: Commit Task 4**

```powershell
git add 魔镜数据台前端页面/worker/index.ts 魔镜数据台前端页面/app/page.tsx 魔镜数据台前端页面/app/agent-dashboard.ts 魔镜数据台前端页面/tests/rendered-html.test.mjs 魔镜数据台前端页面/.dev.vars.example 魔镜数据台前端页面/README.md
git commit -m "feat: connect agent dashboard to real data"
```

---

### Task 5: Cross-repository verification and pull requests

**Files:**
- Verify only; no production file changes unless a failing check identifies an in-scope defect.

**Interfaces:**
- Consumes: Agent commits from Tasks 1-2, backend API from Task 3, and frontend from Task 4.
- Produces: three passing branches/PR updates with explicit deployment order.

- [ ] **Step 1: Verify Mojing Agent**

Run from `E:\mojing_agent`:

```powershell
python -m unittest tests.test_tool_execution_runtime tests.test_session_store_turn_context tests.test_postgres_tool_invocation_repo tests.test_postgres_database_schema -v
python -m compileall -q Mojing simpleclaw tests
git diff origin/main...HEAD --check
```

Expected: pass and no whitespace errors.

- [ ] **Step 2: Verify pre-look backend**

Run from the backend PR worktree:

```powershell
go test ./...
go build ./cmd/dashboard-api
git diff origin/main...HEAD --check
```

Expected: pass and no whitespace errors.

- [ ] **Step 3: Verify pre-look frontend**

Run from the frontend PR worktree:

```powershell
pnpm test
pnpm lint
git diff origin/main...HEAD --check
```

Expected: pass and no whitespace errors.

- [ ] **Step 4: Review privacy and mock-data invariants**

Run:

```powershell
rg -n "chat_messages\.content|input_json|output_summary" backend/internal/dashboard
rg -n "U-8A31|13800130821|MJ-D5M12|periodData|focusUsers|timeMatrix" 魔镜数据台前端页面/app
```

Expected: the backend search finds no selected sensitive payload columns; the frontend search finds no demo data definitions.

- [ ] **Step 5: Push and update PRs**

- Push `codex/agent-dashboard-tracking` and create a Mojing Agent PR against `main`.
- Push the existing pre-look backend branch to update PR #1.
- Push the existing pre-look frontend branch to update PR #2.
- PR descriptions must state: App-only scope, no historical backfill, HotGo unchanged, and deployment order Agent -> pre-look backend -> pre-look frontend.

- [ ] **Step 6: Report the real PostgreSQL integration boundary**

If no test database DSN is available, report that unit/build verification passed but a real PostgreSQL end-to-end query remains a deployment-stage check. Do not claim database integration was executed without evidence.
