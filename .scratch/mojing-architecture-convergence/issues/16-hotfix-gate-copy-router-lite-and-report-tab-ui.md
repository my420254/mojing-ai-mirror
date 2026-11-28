# 16: 收口热修闭环（门禁防泄露文案、全外部引擎默认走 Standard/Lite、报告 Tab 预览清洗）

**What to build:** 为 12–15 之后的 3 项现场体验热修补齐完整的 SDD + TDD + 双盲 `code-review` 闭环：(1) `Mojing/harness/tool_gates.py` 当日重复深度报告拦截文案改为面向用户的友好提示，严禁泄露第三人称内部指令；(2) `Mojing/agent/router.py` 与 `Mojing/agent/semantic_router.py` 将四大外部微服务触发、图片上传（`l0_media`）、卡片点击（`l0_card_action`）、异步系统回执（`l0_system_event`）及灰区/异常兜底统一收口至 `STANDARD (lite)`，`HARD (pro)` 仅保留高置信度复杂多源推理与失败升级保底；(3) `MagicMirrorFrontEndV2/miniprogram/pages/deep-report-tab/index` 移除被微信胶囊遮挡的右上角按钮、清洗 Markdown 裸符号预览并格式化中文时间、抑制已被最新报告覆盖的过期进度卡。

**Blocked by:** 15: 拆分「深度报告」为底部导航栏正中间一级 Tab（肌肤与护肤之间）

**Status:** resolved

## Acceptance criteria

- [x] 补齐 `mojing_agent` TDD 单测与变异反证：校验 `DeepReportGate` 不再输出第三人称内部指令，`我想做深度报告` / 图片 / 卡片 / 系统事件 / 灰区均走 `STANDARD`，复杂多源分析走 `HARD`
- [x] 补齐 `MagicMirrorFrontEndV2` TDD 单测与变异反证：校验 Markdown 摘要清洗、中文时间格式化与过期进度卡抑制逻辑
- [x] 跑通 `mojing_agent` 受影响测试与 `run_arch_watchdog.sh`、小程序 `npm run typecheck && npm run test:realtime && npm run build`
- [x] 通过两个独立全新子代理的双盲 `code-review`（Standards 轴 + Spec 轴），无阻塞问题后提交干净 Commit 并标为 `resolved`

## Comments

- **Commits**: `mojing_agent` (`d838907`, `61c0cd6`, `d6d0726`, Ticket 16 final commit) & `MagicMirrorFrontEndV2` (`1e89805`, `53e97a8`, Ticket 16 final commit) on `feat/architecture-convergence`.
- **双盲复审闭环**: 针对 `Standards Code Reviewer` 与 `Spec Code Reviewer` 指出的全部阻塞项已完成修复（`turn_orchestrator.py` 卡片直通 `STANDARD`、`semantic_router.py` `aroute_semantic` 超时兜底 `STANDARD`、`deep_report.py` 改用 `BACKEND_SERVICE_BASE_URL` 并校验 `raise_for_status()`、`deep-report-tab` 去除 `.catch(() => null)` 吞错并增加错误重试页、`deep-report-tab-view.ts` 兼容 iOS `Asia/Shanghai` 空格时间并清洗全部常见 Markdown 语法、`skin-diary-tab.ts` 清零空 `catch`）。
- **验证**: `test_convergence_16_gate_copy_and_router_lite.py` + `test_mojing_tool_gates.py -k "not skin_diary"`（25 passed）、`pytest -k "router"`（28 passed）、`run_arch_watchdog.sh`（0 新增违规，存量棘轮 152→150）、小程序 `typecheck + test:realtime + build` PASS。
