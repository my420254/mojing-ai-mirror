# Ticket 05: 三端跨仓全量门禁、本地双服务真链路联调与生产级终审

Status: resolved
Depends-On: issues/04-stateless-dockerfiles-and-three-repo-github-actions.md
Spec: `/home/yang/mojing/.scratch/adr-0010-production-ci-cd-and-stateless-agentops/spec.md`

## 一、目标

对 Ticket `01`~`04` 落地的三端生产级改造执行**全量自动化门禁 + 本地运行中服务（Go `:8011` + Python `:8003` + 真实 PG/Redis）端到端真请求验尸**，确保没有任何纸面配置或假绿测试。

## 二、必跑实测门禁清单（缺一不可）

1. **防篡改与三端静态/单测全绿**：
   - `mojing_agent`：
     - `git diff --exit-code -- eval/golden/ eval/reports/` 退出码 `0`；
     - 校验 `eval/regression/production_bad_cases.jsonl` 与 `eval/calibration/judge_human_gold.jsonl` SHA256 与预置基线一致；
     - `.venv/bin/python -m compileall -q Mojing eval` 退出码 `0`；
     - `bash script/run_arch_watchdog.sh` 通过且 `新增越界违规=0`；
     - `PYTHONPATH=/home/yang/mojing/mojing_agent .venv/bin/python -m pytest tests/ -q` 全绿（`0 failed`）。
   - `mojing-backend`：
     - `go vet ./... && go test -race -count=1 ./...` 全绿。
   - `MagicMirrorFrontEndV2`：
     - `npm run typecheck && npm run test:realtime && npm run build` 全绿。
   - Docker 构建核验：若本机 `docker info` 可用，实跑 `docker build` 验证 `mojing_agent` 与 `mojing-backend` 镜像构建成功；若本机无 Docker daemon 权限，必须如实说明原因并通过 `test_ci_and_docker_contracts.py` 核验全部 `COPY` 源路径与语法合法。

2. **本地双端重启与跨服务真链路验尸（真实 HTTP + 真实 Redis + 真实 Prometheus）**：
   - 按 `mojing-verify-and-debug` 重启 `:8003` `mojing_agent` 与 `mojing-backend`（`bash scripts/dev_stack.sh reload`）；
   - **探针脱敏与就绪核验**：`curl --noproxy '*' -fsS http://127.0.0.1:8003/healthz` 与 `/readyz` 返回 `200`，且响应 JSON 中**不含** `active_sessions`；
   - **Redis 动态 A/B 秒级热切换核验**：向本地真实 Redis 写入 `mojing:ab:overrides`（将 `prompt_advisor_ab:enabled=1, prompt_advisor_ab:ratio=0.0` 切换为 `1.0`），在**不重启 `:8003`** 的前提下验证 `evaluate_experiments_async` 分流结果即时翻转，验证完毕立即 `DEL mojing:ab:overrides` 恢复现场；
   - **跨端赞/踩反馈真链路核验**：构造合法 JWT（或通过运行中 `mojing-server :8011` 真实会话反馈路由 -> `:8003/agent/feedback`）发起一次 `rating="down"` 真 HTTP 请求，抓取 `http://127.0.0.1:8003/metrics` 验证 `mojing_ab_proxy_events_total` 中 `event="thumbs_down"` 计数真实 `+1`！

3. **真实 Token 影子重放与上线门禁复核**：
   - 运行 `.venv/bin/python eval/replay_and_shadow.py --input-jsonl eval/regression/production_bad_cases.jsonl --limit 2 --out-json /tmp/adr0010_shadow.json`，核验报告中 `control_avg_tokens` 来自真实模型 `usage_metadata` 且 PG 零测试脏数据；
   - 运行 `.venv/bin/python eval/run_convergence_eval.py --mode full --module regression --out-prefix /tmp/adr0010_reg --force-overwrite` 与 `.venv/bin/python eval/release_gate.py --regression-json /tmp/adr0010_reg.json`，确认退出码 `0`（`12/12` 全过）；
   - 100% 清理 `/tmp/adr0010_*`、测试产生的 Redis key 与测试数据库记录。

## 三、交付要求

将工单 `05` 顶部更新为 `Status: resolved`，分别输出 `mojing_agent`、`mojing-backend`、`MagicMirrorFrontEndV2` 三端的 `git status -s` / 新增与改动文件清单，以及上述全部实测门禁的真实运行输出报告。
