# 05: 全量门禁回归、架构看门狗与本地 :8003 真链路验尸

Status: resolved
Type: task
Blocked by: 01, 02, 03, 04

## 目标

完成 `01`~`04` 全部代码收口后的全套确定性门禁、真实 HTTP/SSE 端到端链路验尸与测试脏数据清理。

## 验收步骤（必须逐项实跑并记录真实输出）

1. **静态编译与只读红线核验**：
   - `cd /home/yang/mojing/mojing_agent && ./.venv/bin/python -m compileall -q Mojing`
   - `git -C /home/yang/mojing/mojing_agent diff -- eval/golden/`（输出必须为空）
   - `git -C /home/yang/mojing/mojing-backend status -s`（确认未碰 SQL 迁移与 Go 代码）
2. **架构看门狗与全量测试套件**：
   - `cd /home/yang/mojing/mojing_agent && bash script/run_arch_watchdog.sh`（确认 `PASSED: 新增越界违规=0`）
   - `cd /home/yang/mojing/mojing_agent && PYTHONPATH=/home/yang/mojing/mojing_agent ./.venv/bin/python -m pytest tests/ -q`（全套单测 100% 通过）
3. **重启本地 `:8003` 服务并做全栈 `:8000 -> :8011 -> :8003` 真链路验收**：
   - 按 `README.md` 契约重启 Agent：`./script/stop_local_agent.sh && ./script/start_local_agent.sh 8003`
   - 检查 `bash /home/yang/mojing/mojing-backend/scripts/dev_stack.sh status` 四端（`:8000 / :8011 / :8012 / :8003`）均为 `200`。
   - 通过网关 `:8000` 发送真实 SSE 对话请求验证：
     1. 常规问候与天气预取单跳响应正常（TTFT `~1s` 左右）；
     2. 触发一次记忆写入（如 `remember` 或多轮冲突偏好更新）并检索，核验 PG `agent.agent_memories` 旧状态标为 `outdated`、仅 `active` 被召回；
     3. 检查当日 `script/run/logs/$(date +%Y-%m-%d)/local-agent.log`，确认启动无僵尸 `SubagentStore` 日志、后台无 `MojingDreamSubagentRunner` 400 / JSON 解析错误。
4. **测试脏数据清理与 Diff 自检**：
   - 清理真链路验收产生的临时会话、消息、测试记忆行与临时 Redis 键；
   - 执行 `git -C /home/yang/mojing/mojing_agent status -s` 与 `git -C /home/yang/mojing/mojing_agent diff --stat` 自检，将 `01`~`05` 工单顶部状态全部更新为 `Status: resolved`。

## Comments
