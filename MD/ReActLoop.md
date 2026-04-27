# ReAct Loop 重构思考

## 最小内核

```python
async def run(self, user_input: str) -> AsyncIterator[Event]:
    self.messages.append(UserMessage(user_input))
    while True:
        text_buffer = ""
        tool_calls = []
        async for chunk in self.llm.stream(self.messages, tools=self.tool_registry.schemas()):
            if isinstance(chunk, TextChunk):
                yield TextEvent(chunk.token)      # 流式推给前端
                text_buffer += chunk.token         # 同时 buffer
            elif isinstance(chunk, ToolCallChunk):
                tool_calls.append(chunk)           # 收集工具调用
        self.messages.append(AssistantMessage(text_buffer, tool_calls))
        if not tool_calls:
            yield DoneEvent()
            break
        results = await asyncio.gather(*[
            self.tool_registry.execute(call) for call in tool_calls
        ])
        for call, result in zip(tool_calls, results):
            yield ToolResultEvent(call.name, result)
            self.messages.append(ToolResultMessage(call.id, result))
```

---

## 设计直觉的验证

你的表述：**"让 text 流式输出给到前端页面，同时 buffer，当工具使用的时候，阻塞，最后给到 tool registry execute"**

这个直觉是准确的，代码完全对应：

```
yield TextEvent(chunk.token)        → 流式推给前端
text_buffer += chunk.token          → 同时 buffer（供后续追加进 messages）
async for 结束后 asyncio.gather(...)  → 阻塞点在这里
self.tool_registry.execute(call)    → 工具注册表执行
```

---

## 一个细节值得精确：阻塞发生的时机

"当工具使用的时候阻塞"——**不是在 stream 里看到工具调用时立刻阻塞**，而是 **LLM 整个流式输出结束之后** 才进入阻塞执行阶段。

原因：工具调用的参数是流式增量到来的（`input_json_delta`），在流没结束之前参数是不完整的，无法执行。

```
LLM 流式输出：
  text_delta: "好的，我来查一下"    → yield TextEvent，push text_buffer
  text_delta: "你的皮肤数据"        → yield TextEvent，push text_buffer
  tool_use_start: search(...)       → ToolCallChunk，先放进 tool_calls 列表
  input_json_delta: {"query":       → 参数还没结束，继续收
  input_json_delta: "皮肤"}         → 参数完整了
  content_block_stop                → 这时工具才可执行

async for 结束                      ← 阻塞点在这里
await asyncio.gather(...)           ← 真正阻塞，等所有工具结果
```

`text_buffer` 存在的意义正在于此：前端需要实时 token，`messages.append` 需要完整文本，这是同一个流的**两个消费者**，buffer 把它们解耦。

---

## 进阶：CC 的 StreamingToolExecutor 做了什么

CC 在这里做了一个优化——不等整个流结束，**收到 `content_block_stop`（单个工具块完整）就立刻启动执行**，LLM 可能还在流式输出其他文字块：

```
LLM 流式输出：
  text_delta: "好的..."              → yield TextEvent
  content_block_stop: search(args)   → 立刻 StreamingToolExecutor.addTool()  ← 工具已启动
  text_delta: "我再看看..."          → yield TextEvent（工具在后台跑着）
  content_block_stop: search2(args)  → 再启动第二个工具
流结束
getRemainingResults()               → 等还没完成的工具
```

效果：工具执行和 LLM 后续输出**时间上重叠**，减少等待。

这是比最小内核更激进的优化，代价是实现复杂一些。最小内核先做对，再考虑这一层。

---

## 与 needs_followup 的结合

从零开始的 agent.md 里已经讨论过：退出条件不应该是"有没有工具调用"，而是**"有没有 loop-coupled 的工具调用"**。

```python
# 当前内核的退出判断
if not tool_calls:
    yield DoneEvent()
    break

# 更准确的退出判断
if not any(needs_followup(call) for call in tool_calls):
    yield DoneEvent()
    break
```

`needs_followup` 是工具注册时声明的属性：

```
loop-coupled 工具（needs_followup=True）：
  read_file, search, get_skin_profile
  → 结果必须注入 messages，触发下一轮 LLM

loop-decoupled 工具（needs_followup=False）：
  generate_skin_diary, send_notification, write_log
  → 纯副作用，结果走外部通道，Loop 当轮该结束就结束
```

实现时，`asyncio.gather` 只等 loop-coupled 工具；loop-decoupled 工具 `create_task` 丢后台，不进 `messages`：

```python
coupled = [call for call in tool_calls if self.tool_registry.needs_followup(call)]
decoupled = [call for call in tool_calls if not self.tool_registry.needs_followup(call)]

# decoupled：丢后台，不等
for call in decoupled:
    asyncio.create_task(self.tool_registry.execute(call))

# coupled：等结果，注回 messages
if not coupled:
    yield DoneEvent()
    break

results = await asyncio.gather(*[self.tool_registry.execute(call) for call in coupled])
for call, result in zip(coupled, results):
    yield ToolResultEvent(call.name, result)
    self.messages.append(ToolResultMessage(call.id, result))
```

---

## 当前实现（nanobot）与最小内核的对比

nanobot 的 `run_agent_loop` 已经实现了上面的核心思路，差异主要是：

| 点 | 最小内核 | nanobot 当前 |
|---|---|---|
| 流式推进 | `yield TextEvent` | `on_progress(chunk)` 回调 |
| 工具并行 | `asyncio.gather` | 串行 for 循环 |
| loop-coupled 区分 | `needs_followup` | 无（所有工具都触发下一轮） |
| StreamingToolExecutor | 无 | 无 |

**串行执行工具**是目前最大的性能缺口——一轮 LLM 调用返回多个工具时，当前是一个一个跑，改成 `asyncio.gather` 是低风险高收益的优化。

---

## 重构方向小结

1. **最小内核先跑通**：LLM stream → text yield + buffer → 工具 gather → append → 循环
2. **needs_followup 区分**：loop-decoupled 工具不触发下一轮，结果丢后台
3. **工具并行化**：同一轮的多个 loop-coupled 工具改成 `asyncio.gather`
4. **StreamingToolExecutor（可选）**：工具块完整即启动，不等整个流结束

前三步是正确性和性能的基础，第四步是延迟优化，按需来。
