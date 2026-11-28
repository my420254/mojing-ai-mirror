# 02: 唯一网关入口收口、全链路 X-Trace-Id 贯通、对象存储单点管钥与解绑/注销隐私清零

**What to build:** 打通从**小程序端**发起请求起即生成并携带唯一 `X-Trace-Id`，一路原样穿透网关、业务总管、护肤大脑、消息队列与可观测平台；封死外部绕过业务总管直接请求护肤大脑内部端口的后门（仅保留**硬件魔镜端**仿真器显式开启的本机单组件压测开关，不作为生产协议）；收回护肤大脑重复持有的云端对象存储签名密钥，统一由业务总管单点签发短时效媒体访问链接；焊死设备解绑瞬间切断历史主人归属校验（防串号）及账号注销一键级联清除全部照片、上传单据、记忆与向量分块的隐私合规能力。明确不触碰对话循环内部逻辑与数据库表删减。

**Blocked by:** 01: 工作区 Git 基线封存、静态架构看门狗门禁与改前 6 大模块基线分采集

**Status:** resolved

## Acceptance criteria

- [x] **黄金用例 `G-DATA-03` 通过**：**小程序端**普通请求与流式聊天自动注入 `X-Trace-Id`，真链路实测同一追踪号在网关、业务总管、护肤大脑、消息队列与追踪平台日志中 100% 一致无覆盖
- [x] **黄金用例 `G-SEC-01` & `G-SEC-02` 通过**：未携内部授权凭证直连护肤大脑被立即拒绝；设备解绑或换绑新主人后，旧主人相关会话事件被严格拦截丢弃，零跨用户串号；双端严格保持**提示词端面分离**
- [x] **黄金用例 `G-SEC-03` 通过**：执行账号注销清理后，按原用户标识查询媒体引用、个人知识库分块、记忆文档与缓存均返回 `0` 条记录
- [x] 护肤大脑配置与运行期不再直接持有对象存储主密钥签链，媒体预签名统一经业务总管完成，测肤与报告图片读取正常无退化
- [x] 严格执行 Agent TDD（先写红灯测试 → 实现变绿灯 → 变异反证注释鉴权/追踪头验证必红），跑通相关仓库全量回归测试与双盲 `code-review`

## Comments

- **完成时间**: 2026-11-25
- **分支与提交记录（`feat/architecture-convergence`）**:
  - `mojing_agent`: `73e6f11` -> `8860c15` (`feat(convergence-02): enforce single gateway auth, e2e trace-id, backend-only TOS signing, and account privacy wipe`)
  - `mojing-backend`: `c494a61` -> `b725097` (`feat(convergence-02): enforce single gateway auth, e2e trace-id, backend-only TOS signing, and account privacy wipe`)
  - `MagicMirrorFrontEndV2`: `c201e1f` -> `094904a` (`feat(convergence-02): enforce single gateway auth, e2e trace-id, backend-only TOS signing, and account privacy wipe`)
  - `virtual-mirror`: 同步收口默认 `ingress_mode="gateway"` 并携带 `device_access_token` 与 `binding_id`
- **实跑验证命令与关键证据**:
  - **TDD 与变异反证**：三端先红后绿；临时覆盖 `X-Trace-Id`、旁路 `:8003` 鉴权中间件、注释 `delete_tenant_data` 时对应测试全部立即变红，恢复后全绿
  - **全量测试与静态看门狗**：`bash /home/yang/mojing/mojing_agent/script/run_arch_watchdog.sh` -> 退出码 `0`；`mojing_agent` `pytest tests/api/test_convergence_02_security_and_trace.py -q` -> `12 passed`；`mojing-backend` `bash scripts/check.sh && go test -race -count=1 ./...` -> 全绿零竞态；`MagicMirrorFrontEndV2` `npm run typecheck && npm run test:realtime && npm run build` -> `249/249 passed`；`virtual-mirror` 全量套件 -> `16 passed`（含真链路热点扫码配网、MQTT 调光拍照上传 TOS、经唯一网关 `:8000` 语音对话与打断）
  - **四服务真进程 + 实库 E2E 指标**：
    - `G-SEC-01`: 未鉴权直敲 `:8003/agent/*` 返回 `401 SERVICE_AUTH_INVALID`（`2.76~3.48ms <= 50ms`，`0 Token`）；未携设备凭证请求 `/agent/forward/*` 返回 `401 DEVICE_TOKEN_REQUIRED`；设备换绑后旧主人事件返回 `409 DEVICE_OWNERSHIP_STALE`（`8.55ms`），旧主人聊天表增量 `0`
    - `G-DATA-03`: 同一 `X-Trace-Id` (`trace-g-data-03-cc9f1ba7`) 100% 原样贯通 Nginx、Go `server.log`、Python `local-agent.log`、Kafka Header -> Go `worker.log` 与 Langfuse Root Trace
    - `G-SEC-02`: 硬件端稳态 `TTFT = 772.4ms <= 1.5s`（`0` 触屏词汇），小程序端稳态 `TTFT = 819.5ms <= 1.5s`
    - `G-SEC-03`: `POST /api/mojing/user/cancel` 同步耗时 `160.59ms <= 1.0s`（`0 Token`），注销后实库 `backend.*`、`agent.personal_rag_chunks`、`agent_documents`、本地上传目录、TOS 对象及双端段边界锚定 Redis 键全部为 `0`（邻近用户 `user_10` 键 100% 无误伤）
    - **TOS 单点管钥**: 移除 `mojing_agent` 本地 TOS AK/SK 签链代码与 `.env.example` 配置，经 `mojing-backend` `/internal/agent/media-download-url` 成功签发有效预签名直链
  - **两轮独立双盲 `code-review`**: 首轮与次轮检出的 `/agent/forward/*` 设备鉴权、段边界锚定 Redis 清理、UUID 日志掩码、`acquire_readonly`、`virtual-mirror` `device_access_token`、`subagent_store` 清理等项已 100% 清零并通过验证
