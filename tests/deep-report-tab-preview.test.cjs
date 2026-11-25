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

test('cleanReportPreview strips markdown table, headings, bold, links, quotes, lists, and footnotes', () => {
  const view = loadTsModule('miniprogram/utils/deep-report-tab-view.ts')
  const raw = '# 杨小镜护肤方案报告\n## 一、肤况总览\n> **核心结论**：查看[详情](https://x.com) `vc`\n- 日光性黑子[^1] | 左面颊\n---'
  const preview = view.cleanReportPreview(raw)
  assert.equal(preview.includes('#'), false)
  assert.equal(preview.includes('|'), false)
  assert.equal(preview.includes('---'), false)
  assert.equal(preview.includes('[^1]'), false)
  assert.equal(preview.includes('**'), false)
  assert.equal(preview.includes('`'), false)
  assert.equal(preview.includes('https://'), false)
  assert.ok(preview.includes('日光性黑子'))
  assert.ok(preview.includes('详情'))

  const collapsedSingleLine = '# 杨小镜个人护肤方案报告 ## 一、肤况总览 | 信号名称 | 分布区域 | 核心机制 | |:---|:---|:---| | 雀斑 | 鼻子、左面颊、右面颊 | 遗传+紫外线协同，黑素细胞功能亢进 [^1][^2] | | PIH黑痘印 | 下巴 | 炎症后黑色素异常沉积 [^3] |'
  const cleanedSingle = view.cleanReportPreview(collapsedSingleLine)
  assert.equal(cleanedSingle.includes('#'), false)
  assert.equal(cleanedSingle.includes('|'), false)
  assert.equal(cleanedSingle.includes(':---'), false)
  assert.equal(cleanedSingle.includes('[^'), false)
  assert.equal(cleanedSingle.includes('信号名称'), false)
  assert.ok(cleanedSingle.includes('雀斑'))
})

test('formatReportTime formats ISO timestamps and handles empty/whitespace cleanly', () => {
  const view = loadTsModule('miniprogram/utils/deep-report-tab-view.ts')
  const out = view.formatReportTime('2026-11-25T06:57:17.854327Z')
  assert.match(out, /^2026年11月25日 \d{2}:\d{2}$/)
  assert.equal(view.formatReportTime(''), '')
  assert.equal(view.formatReportTime('   '), '')
})

test('isDeepReportTaskSuperseded handles both ISO and Asia/Shanghai space-separated backend timestamps', () => {
  const view = loadTsModule('miniprogram/utils/deep-report-tab-view.ts')
  // 14:40:00+08:00 == 06:40:00Z < 06:57:17Z -> superseded
  assert.equal(
    view.isDeepReportTaskSuperseded('2026-11-25 14:40:00', '2026-11-25T06:57:17Z'),
    true,
  )
  // 15:05:00+08:00 == 07:05:00Z > 06:57:17Z -> still active
  assert.equal(
    view.isDeepReportTaskSuperseded('2026-11-25 15:05:00', '2026-11-25T06:57:17Z'),
    false,
  )
})

test('deep-report-tab header does not render capsule-colliding history button', () => {
  const wxml = fs.readFileSync(
    path.resolve(__dirname, '..', 'miniprogram/pages/deep-report-tab/index.wxml'),
    'utf8',
  )
  assert.equal(wxml.includes('report-tab__history-btn'), false)
})

test('buildDeepReportTabHighlights extracts score, skinType, radar bars, and signal tags', () => {
  const view = loadTsModule('miniprogram/utils/deep-report-tab-view.ts')
  const highlights = view.buildDeepReportTabHighlights({
    overallScore: 84,
    signalNames: ['雀斑', 'PIH黑痘印', '大美女', '摩擦暗沉'],
    pageData: {
      overview: {
        skinAttribute: { skinType: '混合性肤质' },
        radarDimensions: [
          { name: '水分', value: 82 },
          { name: '屏障', value: 78 },
          { name: '光泽', value: 85 },
        ],
      },
    },
  })
  assert.equal(highlights.overallScore, 84)
  assert.equal(highlights.skinType, '混合性肤质')
  assert.equal(highlights.radarDimensions.length, 3)
  assert.deepEqual(highlights.signalTags, ['雀斑', 'PIH黑痘印', '摩擦暗沉'])
})
