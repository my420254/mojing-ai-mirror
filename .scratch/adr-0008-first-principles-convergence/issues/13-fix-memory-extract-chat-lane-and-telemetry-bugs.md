# Issue 13: 修复 `memory_extract` 滑窗归档崩溃、`turn_runner` 遥测报错，并打通 `chat` 闲聊车道记忆与人设

Status: resolved
Depends-On: issues/12-retire-cold-path-and-deterministic-continuation.md
Spec: `/home/yang/mojing/.scratch/adr-0008-first-principles-convergence/spec.md`

## 一、背景与真实故障证据

在 `:8003` 现场日志（`local-agent.log`）中抓到三处确定性缺陷：
1. **滑窗记忆归档 100% 死信崩溃**：当会话消息满 20 条触发 `maybe_compress` 淘汰旧消息进入 `worker-memory-extract` 时，`Mojing/memory/memory_extract.py:638-649` 的 `_memory_snapshot` 调用 `MemorySnapshot(items=[...], metadata={"source": source, "count": len(items)})`，但 `Mojing/memory/ledger.py` 的 `MemorySnapshot` 字段实为 `(items, source, captured_at_ms)`，导致每次重试 3 次均报 `TypeError: MemorySnapshot.__init__() got an unexpected keyword argument 'metadata'` 坠入死信队列！
2. **回合结束遥测导出必崩**：`Mojing/api/turn_runner.py:729` 在 `_export_langfuse_sync` 的 `metadata` 字典中残留了未定义变量 `"judge_sampling_reason": judge_sampling_reason`，导致每轮对话结束后台报 `NameError: name 'judge_sampling_reason' is not defined`。
3. **`chat` 闲聊车道脱离记忆与唯一人设**：`Mojing/agent/turn_orchestrator.py:372-418` 的 `_run_chat_lane` 既没有读取唯一人设文件 `SOUL.md`（而是在第 401 行硬编码了一段 Python 字符串），也没有读取用户的 `USER.md` 核心画像，导致闲聊车道模型对用户肤质、过敏原与昵称完全失忆。

## 二、精确改造清单

### 1. 修复 `Mojing/memory/memory_extract.py` 滑窗归档异常
- 修改 `Mojing/memory/memory_extract.py` 第 638-649 行 `_memory_snapshot(items: list, *, source: str) -> MemorySnapshot`：
  ```python
  def _memory_snapshot(items: list, *, source: str) -> MemorySnapshot:
      return MemorySnapshot(
          items=[
              {
                  "key": str(getattr(item, "key", "") or ""),
                  "description": str(getattr(item, "description", "") or ""),
                  "content": str(getattr(item, "content", "") or ""),
              }
              for item in items
          ],
          source=str(source or "main"),
      )
  ```
- 全局搜索 `MemorySnapshot(` 确认全仓无其他 `metadata=` 旧关键字调用。

### 2. 修复 `Mojing/api/turn_runner.py` 遥测残留 `NameError`
- 删除 `Mojing/api/turn_runner.py` 第 729 行 `"judge_sampling_reason": judge_sampling_reason,`。
- 检查 `_finish` 与 `_export_langfuse_sync` 中所有被引用的局部变量均已明确定义，确保导出线程零异常。

### 3. 打通 `Mojing/agent/turn_orchestrator.py` 的 `_run_chat_lane` 与 `SOUL.md` + `USER.md`
- 移除 `_run_chat_lane` 中硬编码的 `SystemMessage(content="你是`魔镜`……")`。
- 改为统一加载唯一人设真源 + 轻量 `USER.md` 核心画像：
  - 按 `turn_ctx.get("prompt_surface") or "app"` 读取对应端面的 `SOUL.md`（小程序：`load_workspace_section("SOUL.md")`，硬件端：读取 `Mojing/workspace/device/SOUL.md`，用模块级小字典缓存文本避免每次磁盘 IO）+ 追加一句简短车道边界说明（`"当前为日常轻快问候/闲聊轮次，用 1~2 句自然真诚的话回应即可。"`）。
  - 若 `getattr(c, "document_repo", None) is not None` 且 `tenant_key`（从 `turn_ctx` 或 `loop` 获取；注意向 `_run_chat_lane` 显式传入 `tenant_key` 参数）非空：调用 `await c.document_repo.get(tenant_key, "USER.md")`，经 `Mojing.context.providers.filter_expired_user_memory` 清洗截断（不超过 1200 字符）后，作为用户背景参考段拼入 `SystemMessage`，使 `mini_llm` 在闲聊车道同样掌握用户核心画像与禁忌，且不破坏任何存量路由/流式输出契约。

### 4. 新增回归单元测试
- 在 `tests/memory/`（如 `test_memory_concurrency_and_cpu_decoupling.py` 或新单测函数）新增测试：调用 `_memory_snapshot` 及 `make_memory_extract_executor` 执行一次完整滑窗记忆提炼，断言返回 `status == "succeeded"` 且绝不抛 `unexpected keyword argument 'metadata'`。
- 在 `tests/agent/test_turn_orchestrator.py` 新增测试：
  1. 验证 `_run_chat_lane` 使用 `SOUL.md` 内容并注入清洗后的 `USER.md` 摘要（当 `document_repo` 返回含过敏原的 `USER.md` 时，`mini_llm.astream` 收到的 `SystemMessage` 包含该画像信息且不含硬编码旧字符串）；
  2. 验证 `turn_runner._finish` 在开启 `telemetry` 时同步导出执行 `_export_langfuse_sync` 不抛 `NameError`。

## 三、验收标准

1. `grep -rn "judge_sampling_reason" Mojing/` 输出为空。
2. `pytest tests/memory/ tests/agent/test_turn_orchestrator.py -q` 100% 通过。
