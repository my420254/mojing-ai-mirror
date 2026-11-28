# Issue 15: Phase 3 全量回归、AST 零死模块核验与 `:8003` 纯发图防误触真链路验收

Status: resolved
Depends-On: issues/14-purge-hardcoded-tool-and-context-prompt-pollution.md
Spec: `/home/yang/mojing/.scratch/adr-0008-first-principles-convergence/spec.md`

## 一、目标

对工单 `12`~`14` 的全部改造执行终审：验证零悬空死模块、零僵尸术语残留、常驻工具 Schema 指纹不变、全量单测与路由评测烟测通过，并在重启 `:8003` 后用真实请求 + 真实数据库 + 真实日志验证**“纯发正脸照一句话不说绝不乱承诺/绝不触发肌肤日记”**与**“显式要求测肤后生成日记确定性履约”**。

## 二、必跑检查项（缺一不可）

### 1. 静态、红线与 AST 零死模块核验
1. **零僵尸模块与死话术扫描**：
   ```bash
   grep -rn "ColdPathHook\|cold_path\|obligation_extract\|OBLIGATION_EXTRACT\|PostrunHook\|enqueue_post_turn_tasks\|collect_turn_facts\|judge_sampling_reason\|notify_skin_diary_chat\|肌肤日记助手\|深度报告助手" Mojing/
   ```
   必须输出为空！
2. **语法编译与架构看门狗**：
   ```bash
   .venv/bin/python -m compileall -q Mojing eval
   bash script/run_arch_watchdog.sh
   ```
   必须退出码 `0` 且 `新增越界违规=0`。
3. **只读保护红线核验**：
   ```bash
   git diff --stat -- eval/golden/ eval/reports/
   ```
   必须输出为空，且 `mojing-backend/migrations/` 无任何改动。
4. **AST 全量可达性核验（从 `Mojing.api.server` 出发 `dead=0`）**与**工具 Schema 核验**：
   - 验证常驻 6 核心工具（`retrieve_evidence`、`search_skincare_knowledge`、`load_skill`、`list_skincare_cabinet`、`query_weather`、`check_runtime_status`）及 `remember`、`mutate_skincare_cabinet` 的模型可见 JSON Schema 保持不变；
   - 验证 `analyze_image` 含可选 `after_complete`（默认 `"none"`），`deep_research` 含可选 `after_complete`（默认 `"none"`），且所有 `InjectedToolArg` 均不泄露到模型可见 Schema。

### 2. 全量单测与评测总控烟测
1. 全量 `PYTHONPATH=/home/yang/mojing/mojing_agent .venv/bin/python -m pytest tests/ -q`：`0 failed`。
2. 评测入口烟测：`.venv/bin/python eval/run_convergence_eval.py --mode smoke --module router --out-prefix /tmp/t15_smoke --force-overwrite` 通过并清理 `/tmp/t15_smoke*`。

### 3. 本地 `:8003` 重启真链路 E2E 验收与日志验尸
重启本地 `:8003` 服务（`./script/stop_local_agent.sh && ./script/start_local_agent.sh 8003`），使用独立测试 `tenant_key` 实测以下 3 个真实场景并查验 PG 与 `local-agent.log`：
1. **场景 A（核心复现验收：纯发正脸照、`message=""` 啥也不说）**：
   - 构造一张清晰测试人脸图（或已有测试人脸 URL / base64），向 `POST http://127.0.0.1:8003/agent/ingress` 发送 `{"tenant_key": tenant_key, "session_id": session_id, "message": "", "media": [face_img], "stream": True}`。
   - **硬断言**：
     - 助手可见回复仅说明看图观察与“已提交肤况检测”，**严禁包含 `"肌肤日记"` 或 `"深度报告"` 或 `"深度分析报告"`**！
     - 查询 PG `agent.agent_obligations WHERE user_id = $1`：**记录数必须等于 `0`**！
     - 查询 PG `agent.agent_runtime_tasks WHERE tenant_key = $1 AND task_type IN ('skin_diary_generation', 'deep_research', 'obligation_extract')`：**记录数必须等于 `0`**！
2. **场景 B（确定性串联验收：发图同时明确要求“测完肤顺便帮我生成今天的肌肤日记”）**：
   - 验证 `AnalyzeImageTool` 传入 `after_complete="skin_diary"`（或端到端请求）时，`agent.agent_obligations` 精准创建 `1` 条 `source="tool_explicit"`、`action_type="generate_skin_diary"`、`dependency_ref_id=task_id` 的待办。
3. **场景 C（`chat` 车道记忆打通 + 日志零后台异常验尸）**：
   - 先写入一条 `USER.md` 核心信息，发送闲聊问候触发 `chat` 车道，正常流式返回；
   - 触发一次 `memory_extract`（或检查最新 `local-agent.log` 新增行），确认新增日志中 **0 条** `MemorySnapshot.__init__() got an unexpected keyword argument 'metadata'`、**0 条** `judge_sampling_reason` 报错！
4. **100% 清理测试脏数据**：
   - 清理本次测试创建的 PG 行（`agent.agent_obligations`、`agent.agent_media_assets`、`agent.agent_runtime_tasks`、`backend.users` 等）并调用 `POST /internal/agent/privacy/wipe` 返回 `200`。

## 三、交付要求

将工单 `15` 顶部状态更新为 `Status: resolved`，单列白名单测试改动说明，输出最终 `git diff --stat` 与真实命令/DB/日志验收报告。
