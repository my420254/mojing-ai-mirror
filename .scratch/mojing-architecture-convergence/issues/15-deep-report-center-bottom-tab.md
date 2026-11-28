# 15: 拆分「深度报告」为底部导航栏正中间一级 Tab（肌肤与护肤之间）

**What to build:** 将「深度报告」从「我的」页面拆出，作为微信小程序底部导航栏正中间的一级 Tab：(1) 新增主包 Tab 页 `pages/deep-report-tab/index`，更新 `app.json`、`custom-tab-bar`、`components/hub-tab-bar` 与 `utils/hub-tab-nav.ts`，将底栏调整为 5 栏：`Agent` | `肌肤` | `报告`（居中） | `护肤` | `我的`；(2) 中间「报告」Tab 智能分流：若有生成中任务展示实时进度，若有已生成报告直接展示最新深度报告（顶部带「历史报告」入口），若无报告展示引导生成页；(3) 从 `pages/profile/index.wxml`（「我的」）移除原深度报告入口卡片。

**Blocked by:** 13: 修复深度报告进度条卡 2%、完成态跳转与 Canvas `.exec()` 报错, 14: 校准「肌肤」Tab 点击回访默认日期策略（当天优先 → 最近兜底）

**Status:** resolved

## Acceptance criteria

- [x] 主包新增 `pages/deep-report-tab/index`，`app.json`、`custom-tab-bar`、`hub-tab-bar`、`hub-tab-nav.ts` 更新为 5 栏：`Agent | 肌肤 | 报告 | 护肤 | 我的`
- [x] 「报告」Tab 按「生成中任务 → 最新深度报告（带历史入口）→ 空状态引导」智能分流，原「我的」页深度报告入口已移除
- [x] 补齐前端单测校验 5 栏路由索引与分流逻辑，通过 `npm run typecheck && npm run test:realtime && npm run build` 并独立提交干净 Commit

## Comments

- **Commit**: `MagicMirrorFrontEndV2` on `feat/architecture-convergence`.
- **验证**: `tests/deep-report-bottom-tab.test.cjs` + 全量 `npm run typecheck && npm run test:realtime && npm run build` 全部通过。
