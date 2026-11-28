# Ticket 08: 退役每轮后台 PostprocessHook 双写器，USER.md 对话态写入唯一收敛至 RememberTool

Status: resolved
Spec: `/home/yang/mojing/.scratch/adr-0008-first-principles-convergence/spec.md`
ADR: `/home/yang/mojing/mojing_agent/docs/adr/ADR-0008-three-tier-memory-and-single-agent-convergence.md`

## 一、背景与问题（模块打架根因）

当前每轮用户对话结束后，`Mojing/runtime/post_turn.py` 都会无条件投递 `postprocess` 任务，拉起 `Mojing/agent/background/postprocess.py`（483 行），用 `hook_llm` 跑一整套 `MojingSessionLoop` + 内部工具 `update_user_section` / `append_soul_note` **整段替换** `USER.md` section：
1. 与前景显式 `RememberTool` 职责重叠，存在“后台拿几秒前旧上下文整段覆盖前景刚写入事实”的竞态风险；
2. 每轮对话额外多耗 1 次后台 LLM ReAct 调用；
3. 违背 ADR-0008“L1 `USER.md` 仅低频存储用户显式声明红线/目标与权威报告同步，守住 98.6%+ Prefix Cache”的第一性原则。

## 二、具体改造清单

1. **提取纯确定性 `USER.md` 槽位更新模块 `Mojing/memory/user_doc.py`（零 LLM 调用）**：
   - 从原 `Mojing/agent/background/postprocess.py` 中提取纯函数与常量至新模块 `Mojing/memory/user_doc.py`：
     - `USER_SECTION_KEYS = ("identity", "style", "skin", "lifestyle", "goals")`
     - `load_user_md_template()`、`update_user_section(markdown: str, section: str, content: str) -> str`、`upsert_user_section_bullet(markdown: str, section: str, bullet: str, *, remove_substrings: tuple[str, ...] = ()) -> str`
     - 完整保留安全校验：拒绝 `#/##` 标题注入、拒绝篡改系统受管段 `## Learned Skin Profile`、拒绝写入原始 GPS 经纬度坐标（`_contains_raw_gps_coordinates`）。
2. **在 `RememberTool` 中确定性同步更新 `USER.md` 对应槽位**（`Mojing/tools/remember.py` + `Mojing/api/composition/agents.py`）：
   - `RememberTool.__init__(self, *, db: Any, document_repo: Any | None = None)` 增加可选 `document_repo` 依赖注入（**严禁改动 `RememberArgs` 模型可见 JSON Schema**！）；在 `Mojing/api/composition/agents.py` 构造 `RememberTool(db=infra.db, document_repo=infra.document_repo)` 时传入。
   - 当 `RememberTool.execute` 调用 `MemoryKeeper.store_fact(...)` 返回成功（`stored` / `updated` / `unchanged`）且 `self._document_repo is not None` 时，对需要常驻 L1 的记忆按确定性规则同步至 `USER.md`（若 `store_fact` 已因定位信息拦截返回 `rejected` 则自然不写）：
     - `memory_type in ("allergy", "skin")` -> 槽位 `"skin"`
     - `memory_type == "goal"` -> 槽位 `"goals"`
     - `memory_type == "routine_habit"` 且 `importance >= 4` -> 槽位 `"lifestyle"`
     - `memory_type == "preference"` 且 `importance >= 5` -> 槽位 `"style"`
     - 若存在被 `supersedes_topic` 覆盖的旧内容摘要，则在对应槽位幂等替换旧条目并追加新条目，通过 `self._document_repo.set(clean_tenant, "USER.md", updated, change_source="remember_tool")` 落库（自动触发 `user_read_cache` 失效）。
3. **彻底删除 `PostprocessHook` 及后台 `postprocess` 任务流**：
   - 删除死文件：`Mojing/agent/background/postprocess.py`、`Mojing/runtime/executors/postprocess.py`、`Mojing/workspace/postprocess.md`。
   - 更新 `Mojing/runtime/executors/__init__.py`：移除 `make_postprocess_executor` 导出。
   - 更新 `Mojing/runtime/post_turn.py`：`enqueue_post_turn_tasks` 不再构造和投递 `task_type="postprocess"` 任务，每轮对话后仅投递唯一的 `obligation_extract` 任务（删除仅服务 `postprocess` 的 `_normalize_recent_qa` / `build_recent_qa_context` 若无其他调用者——先 `grep` 确认调用方后一并清理 `turn_runner.py` 中仅给 `postprocess` 传的 `recent_qa` 参数）。
   - 更新 `Mojing/api/composition/background.py`：移除 `PostprocessHook`、`make_postprocess_executor`、`postprocess_executors` 与 `WorkerSpec("worker-postprocess", ...)`；将 `"skin_profile_sync"` 执行器移入保留的内部异步 Worker（如合并至 `worker-obligation-extract` 或独立 `MojingTaskStream.SKIN_PROFILE_SYNC` / 既有内部流——注意核对 `skin_profile_sync` 投递时的 `stream` 字段，确保 `skin_profile_sync` 消费流 100% 匹配畅通！）。
   - 更新 `Mojing/runtime/task_types.py`、`Mojing/runtime/streams.py`、`Mojing/runtime/internal_recovery.py`、`Mojing/tools/runtime_status.py`：移除 `MojingTaskType.POSTPROCESS`（若 `SKIN_PROFILE_SYNC` 原本借用 `MojingTaskStream.POSTPROCESS`，则将流枚举重命名或改为 `SKIN_PROFILE_SYNC = "skin_profile_sync"` 并同步更新所有 `TaskEnvelope(..., stream=...)` 投递处，确保无任何死流或孤儿任务）。
4. **更新白名单单测**：
   - 更新 `tests/agent/test_user_memory_volatile_ttl.py`：改为测试 `Mojing.memory.user_doc` 与 `RememberTool(..., document_repo=...)` 同步更新 `USER.md`、保留 TTL 过滤与拒绝原始 GPS 坐标断言；
   - 更新 `tests/infra/test_outbox_dispatcher.py` 与 `tests/infra/test_outbox_multi_pod_concurrency.py` 中对 `postprocess` 旧任务名的夹具引用。

## 三、验收标准

1. `grep -rn --exclude-dir=__pycache__ "PostprocessHook\|make_postprocess_executor\|workspace/postprocess\.md" Mojing/` 输出为空。
2. `skin_profile_sync`、`obligation_extract`、`memory_extract` 队列投递与 Worker 消费流名称 100% 匹配无断路。
3. `.venv/bin/python -m pytest tests/agent/test_user_memory_volatile_ttl.py tests/memory/ tests/infra/ -q` 全绿，更新本工单顶部 `Status: resolved`。
