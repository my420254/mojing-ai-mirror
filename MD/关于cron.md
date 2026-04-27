# 关于 Cron 任务被立刻执行的问题

## 一、现象

2026-04-24 15:55 的日志：

```
15:55:50  cron_add_once: tenant=1 run_at=2026-04-21T16:43:00 job_id=187c...
                                      ^^^^^^^^^^^^^^^^^^^^^^
                                      ↑ LLM 设定的时间（过去 3 天）
15:55:59  CronScheduler: 发现 1 个到期任务
15:55:59  CronScheduler: 执行 job=187c... type=once tenant=1 session=main:1
15:56:01  CronScheduler: job 执行完毕 reply_len=32
```

用户刚发完消息、还没反应过来，Agent "定好的提醒" 就已经触发回来了。

## 二、根因

**这不是 CronScheduler 的 bug，是 LLM 算错了时间**。调度器行为完全正确——看到 `run_at` 已经过期就立刻执行，这是兜底逻辑，合理。

链路：

```
用户："8 分钟之后提醒我一下"（或类似相对时间）
  ↓
LLM 需要算：run_at = now + 8min
  ↓
但 LLM 不知道 "now" 是几月几号几点几分！
  ↓
瞎猜一个：2026-04-21T16:43:00（训练数据里见过的某个时间/某种模糊估算）
  ↓
cron_add_once(run_at="2026-04-21T16:43:00")
  ↓
Scheduler 30 秒后轮询，发现过期，立刻执行
```

### 三个根因叠加

**1. 工具 schema 完全没告诉 LLM"现在是什么时间"**

`Mojing/tools/cron_tools.py:49-56`：

```python
parameters = {
    "properties": {
        "run_at": {"type": "string", "description": "ISO 8601 datetime string, e.g. '2025-05-01T08:00:00'"},
    },
}
```

- 描述只说格式是 ISO 8601，example 写的还是 `2025-05-01`（一年前）
- 没有"以当前时间为基准计算"的说明
- 没有注入"当前时间"让 LLM 参考

**2. 系统提示 / dynamic_tail 也不含当前时间**

`MainAgent.fetch_dynamic_sections` 注入的是 USER.md + 自拍时距，**不含当前时间戳**。LLM 只能从对话里推测"今天"是什么时候，实际就是瞎猜。

**3. 工具 `execute` 不验证时间是否在未来**

`Mojing/tools/cron_tools.py:70-82`：

```python
async def execute(self, task: str = "", run_at: str = "") -> ToolResult:
    dt = _parse_datetime(run_at)
    if dt is None:
        return ToolResult(content=..., ok=False)
    # ↑ 只检查能不能解析，不检查 dt 是否在过去
    job_id = await self._repo.add(..., run_at=dt)
```

过去的时间被当成合法输入写进 DB，Scheduler 下次 tick 就会触发。

## 三、修复策略（三层，按优先级）

### 🥇 必改 · 工具 execute 里拒绝过去时间

最小动作，防止继续污染 DB：

```python
async def execute(self, task: str = "", run_at: str = "") -> ToolResult:
    dt = _parse_datetime(run_at)
    if dt is None:
        return ToolResult(content="无法解析时间...", ok=False)
    now = datetime.utcnow()
    if dt < now:
        return ToolResult(
            content=json.dumps({
                "ok": False,
                "error": f"run_at={run_at} 在过去；当前时间 {now.isoformat()}。请基于当前时间重新计算。",
            }, ensure_ascii=False),
            ok=False,
        )
```

**好处**：LLM 收到错误回包会二次调用 + 自动修正（ReAct 循环的本能）；用户不会看到"刚创建就执行"的诡异体验。

### 🥈 应改 · 把当前时间注入动态段落

让 LLM 知道"现在几点"。在 `MainAgent.fetch_dynamic_sections` 里加一条：

```python
from datetime import datetime, timezone, timedelta
now_cn = datetime.now(timezone(timedelta(hours=8)))
sections.append(f"当前时间（北京）：{now_cn.strftime('%Y-%m-%d %H:%M %A')}")
```

注意：**会影响 prefix cache 命中率吗？**
- 这段是动态段落（dynamic_tail），不是 stable_prefix，每轮都重算
- 不影响主 Agent 的 stable_prefix 缓存
- 但让 LLM 每轮都"看见"当前时间，算相对时间就准了

### 🥉 可改 · 改工具描述 + 工具 schema 的 example

- 把 example 从 `2025-05-01` 改成 `{当年}-05-01`（但 schema 里没法注入运行时值，只能写"近期"字样）
- description 增加"必须在未来（之后），基于系统提示中的'当前时间'计算"

## 四、建议的修复顺序

1. **先 Step 1（execute 拒绝过去时间）**——立竿见影，挡住脏数据
2. **再 Step 2（注入当前时间）**——让 LLM 有据可查
3. **Step 3 可选**——调 tool description 措辞，但前两步做完通常就对了

## 五、相关的旁枝问题（记一下）

### CronAddIntervalTool 没这个问题

`cron_tools.py:117` `first_run = datetime.utcnow() + timedelta(seconds=interval_s)` —— 自己算的，不依赖 LLM 输入时间。✓

### CronAddCronTool 依赖 cron expression

cron 表达式（`0 8 * * *`）是相对规则，不需要 LLM 知道"当前时间"。✓

### 所以只有 `cron_add_once` 是受害者

修它就够了。
