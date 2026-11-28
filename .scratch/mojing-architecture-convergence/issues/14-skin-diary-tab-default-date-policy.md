# 14: 校准「肌肤」Tab 点击回访默认日期策略（当天优先 → 最近兜底）

**What to build:** 修复 `MagicMirrorFrontEndV2/miniprogram/pages/skin-diary/index.ts` 从底部 TabBar 点击「肌肤」切入时的日期重置逻辑：每次通过底部 Tab 切入均优先定位当天记录；当天无记录时自动定位最近一次记录并展示清晰日期提示（仅在同页内打开日历/详情返回时保留用户手动选择的历史日期）。

**Blocked by:** 无

**Status:** resolved

## Acceptance criteria

- [x] 从底部 TabBar 点击「肌肤」切入时，若之前停留在历史日期，自动重置为「优先当天，无当天则最近一次」；同页内打开日历/历史详情返回时保留所选日期
- [x] 补齐前端单测覆盖「今日有记录 / 今日无记录 / 翻看历史后再点底栏回访」三种场景（Red -> Green -> Mutation Check）
- [x] 小程序 `npm run typecheck && npm run test:realtime && npm run build` 通过并独立提交干净 Commit

## Comments

- **Commit**: `MagicMirrorFrontEndV2` on `feat/architecture-convergence`.
- **验证**: `tests/skin-diary-tab-reset.test.cjs` + 全量 `npm run typecheck && npm run test:realtime && npm run build` 全部通过。
