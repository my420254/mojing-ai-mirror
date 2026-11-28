const test = require('node:test')
const assert = require('node:assert/strict')
const { createRequire } = require('node:module')
const path = require('node:path')
const fs = require('node:fs')
const ts = require('typescript')

function loadTsModule(relPath) {
  const abs = path.resolve(__dirname, '..', relPath)
  const src = fs.readFileSync(abs, 'utf8')
  const { outputText } = ts.transpileModule(src, {
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2020,
      esModuleInterop: true,
    },
  })
  const mod = { exports: {} }
  const localRequire = createRequire(abs)
  const fn = new Function('require', 'module', 'exports', outputText)
  fn(localRequire, mod, mod.exports)
  return mod.exports
}

test('selectVisibleDateLabelIndices preserves first & last and prevents X-axis overlap for 10..50 points', () => {
  const axis = loadTsModule('miniprogram/utils/growth-tracking-axis.ts')

  assert.deepEqual(axis.selectVisibleDateLabelIndices({ count: 0, chartW: 228 }), [])
  assert.deepEqual(axis.selectVisibleDateLabelIndices({ count: 1, chartW: 228 }), [0])
  assert.deepEqual(
    axis.selectVisibleDateLabelIndices({
      count: 4,
      chartW: 228,
      labelWidths: [32, 32, 32, 32],
      minGapPx: 10,
    }),
    [0, 1, 2, 3],
  )

  for (const count of [10, 12, 18, 25, 50]) {
    const chartW = 228
    const widths = Array.from({ length: count }, () => 33)
    const minGapPx = 10
    const selected = axis.selectVisibleDateLabelIndices({
      count,
      chartW,
      labelWidths: widths,
      minGapPx,
    })
    assert.equal(selected[0], 0, `count=${count} must keep first index 0`)
    assert.equal(selected[selected.length - 1], count - 1, `count=${count} must keep latest index`)
    assert.ok(selected.length >= 3, `count=${count} should keep intermediate ticks`)

    const xStep = chartW / (count - 1)
    for (let j = 1; j < selected.length; j++) {
      const prev = selected[j - 1]
      const curr = selected[j]
      assert.ok(curr > prev, 'indices must be strictly increasing')
      const pixelDelta = (curr - prev) * xStep
      const minRequired = (widths[prev] + widths[curr]) / 2 + minGapPx
      assert.ok(
        pixelDelta + 1e-6 >= minRequired,
        `count=${count} pair (${prev},${curr}) delta=${pixelDelta.toFixed(2)} < required=${minRequired}`,
      )
    }
  }
})

test('formatExactChartDate and buildChartPointTooltip format exact YYYY-MM-DD with status and score', () => {
  const axis = loadTsModule('miniprogram/utils/growth-tracking-axis.ts')

  assert.equal(axis.formatExactChartDate('2026-11-26 14:32:10'), '2026-11-26')
  assert.equal(axis.formatExactChartDate('2026-11-05T08:00:00Z'), '2026-11-05')
  assert.equal(axis.formatShortAxisDate('2026-11-26 14:32:10'), '11/26')

  const pt = {
    createTime: '2026-11-26 15:20:00',
    radarDimensions: [
      { name: '匀净度', score: 82, status: '超棒' },
      { name: '屏障健康度', score: 68, status: '稳定' },
    ],
  }
  const overallTip = axis.buildChartPointTooltip(pt, '综合')
  assert.equal(overallTip.date, '2026-11-26')
  assert.equal(overallTip.status, '超棒')
  assert.equal(overallTip.score, 75)
  assert.equal(overallTip.detailText, '2026-11-26 · 综合 · 超棒 75分')

  const dimTip = axis.buildChartPointTooltip(pt, '屏障健康度')
  assert.equal(dimTip.date, '2026-11-26')
  assert.equal(dimTip.status, '稳定')
  assert.equal(dimTip.score, 68)
  assert.equal(dimTip.detailText, '2026-11-26 · 屏障健康度 · 稳定 68分')
})

test('growth-tracking component wires X-axis thinning while keeping all circles interactive', () => {
  const jsSrc = fs.readFileSync(
    path.resolve(__dirname, '..', 'miniprogram/components/biz/growth-tracking/index.js'),
    'utf8',
  )
  const wxmlSrc = fs.readFileSync(
    path.resolve(__dirname, '..', 'miniprogram/components/biz/growth-tracking/index.wxml'),
    'utf8',
  )
  assert.ok(jsSrc.includes('selectVisibleDateLabelIndices'))
  assert.ok(jsSrc.includes('buildChartPointTooltip'))
  assert.ok(wxmlSrc.includes('tipDetailText'))
})
