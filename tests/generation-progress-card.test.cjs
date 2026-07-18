const assert = require('node:assert/strict')
const fs = require('node:fs')
const test = require('node:test')
const ts = require('typescript')

function loadGenerationProgressCard() {
  const filename = require.resolve('../miniprogram/utils/generation-progress-card.ts')
  const source = fs.readFileSync(filename, 'utf8')
  const output = ts.transpileModule(source, {
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2020,
    },
  }).outputText
  const mod = { exports: {} }
  new Function('require', 'module', 'exports', output)(require, mod, mod.exports)
  return mod.exports
}

test('skin diary progress card always uses Chinese and opens its existing detail page', () => {
  const {
    getGenerationProgressCardPresentation,
    resolveSkinDiaryDetailId,
  } = loadGenerationProgressCard()

  assert.deepEqual(
    getGenerationProgressCardPresentation('skin-diary', 'SkinDiary task'),
    { title: '肌肤日记', interactive: true },
  )
  assert.equal(resolveSkinDiaryDetailId('48', '35'), '48')
  assert.equal(resolveSkinDiaryDetailId('', '35'), '35')
  assert.equal(resolveSkinDiaryDetailId('', '', '34'), '')
})

test('existing deep report and skincare cabinet cards remain interactive', () => {
  const {
    getGenerationProgressCardPresentation,
    resolveDeepReportDetailId,
  } = loadGenerationProgressCard()

  assert.deepEqual(
    getGenerationProgressCardPresentation('deep-report', '专属深度报告'),
    { title: '专属深度报告', interactive: true },
  )
  assert.deepEqual(
    getGenerationProgressCardPresentation('skincare-cabinet', ''),
    { title: '护肤品识别', interactive: true },
  )
  assert.deepEqual(
    getGenerationProgressCardPresentation('deep-report', 'DeepResearch task'),
    { title: '深度报告', interactive: true },
  )
  assert.deepEqual(
    getGenerationProgressCardPresentation('skincare-cabinet', 'SkinVault task'),
    { title: '护肤品识别', interactive: true },
  )
  assert.equal(resolveDeepReportDetailId('46', 'deep-task-1'), 'deep-task-1')
  assert.equal(resolveDeepReportDetailId('', 'deep-task-1'), 'deep-task-1')
})
