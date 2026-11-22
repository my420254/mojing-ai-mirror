const assert = require('node:assert/strict')
const fs = require('node:fs')
const test = require('node:test')
const ts = require('typescript')

function loadPage() {
  const source = fs.readFileSync(require.resolve('../miniprogram/pages/skin-diary/task/index.ts'), 'utf8')
  const output = ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
  }).outputText
  let page
  new Function('require', 'exports', 'Page', 'wx', output)(
    () => ({}), {}, (value) => { page = value }, { showToast() {} },
  )
  page.data = structuredClone(page.data)
  page.setData = (patch) => Object.assign(page.data, patch)
  return page
}

function applySteps(page) {
  page._applyRecord({
    morningSteps: [],
    eveningSteps: [
      { order: 1, title: '清洁', usage: '清洁说明', effect: '清洁作用', focus_area: '鼻翼' },
      { order: 2, title: '保湿', usage: '保湿说明', effect: '保湿作用', focus_area: '  ' },
    ],
    chips: [{ label: '黑眼圈' }],
  }, 'evening')
}

test('切换护理步骤后不会沿用上一步重点或检测标签', () => {
  const page = loadPage()
  applySteps(page)
  assert.equal(page.data.focusText, '鼻翼')
  assert.equal(page.data.taskHeadline, '清洁 · 重点鼻翼')
  page.onNext()
  assert.equal(page.data.focusText, '按本步说明护理')
  assert.equal(page.data.taskHeadline, '保湿')
  assert.equal(page.data.currentStep.usage, '保湿说明')
  page.onPrevious()
  assert.equal(page.data.focusText, '鼻翼')
})

test('首尾步骤边界与完成态不会越界', () => {
  const page = loadPage()
  applySteps(page)
  page.onPrevious()
  assert.equal(page.data.currentStepIndex, 0)
  page.onCompleteCurrentStep()
  assert.equal(page.data.currentStepIndex, 1)
  assert.equal(page.data.isFinished, false)
  page.onNext()
  assert.equal(page.data.currentStepIndex, 1)
  page.onCompleteCurrentStep()
  assert.equal(page.data.isFinished, true)
  assert.equal(page.data.progressPercent, 100)
  page.onPrevious()
  assert.equal(page.data.currentStepIndex, 1)
})

test('任务未加载或为空时不会被误标记为已完成', () => {
  const page = loadPage()
  page.onCompleteCurrentStep()
  assert.equal(page.data.isFinished, false)
  page._applyRecord({ morningSteps: [], eveningSteps: [] }, 'evening')
  assert.equal(page.data.viewState, 'error')
  page.onCompleteCurrentStep()
  assert.equal(page.data.isFinished, false)
})

 test('用量、区域、手法取自当前步骤，切换后重置', () => {
  const page = loadPage()
  page._applyRecord({ morningSteps: [], eveningSteps: [
    { order: 1, title: '舒缓精华', usage: '取2滴，从外向内轻柔按压。', effect: '护理说明', focus_area: '两颊' },
    { order: 2, title: '保湿', usage: '参考产品说明。', effect: '护理说明', focus_area: '鼻翼' },
  ] }, 'evening')
  assert.equal(page.data.amountText, '2滴')
  assert.equal(page.data.methodText, '从外向内轻柔按压')
  assert.equal(page.data.showCheekFocus, true)
  page.onNext()
  assert.equal(page.data.amountText, '按产品说明')
  assert.equal(page.data.methodText, '按步骤说明操作')
  assert.equal(page.data.showCheekFocus, false)
})

test('手法摘要不把禁止动作提取为护理指引', () => {
  const page = loadPage()
  page._applyRecord({ morningSteps: [], eveningSteps: [
    { order: 1, title: '护理', usage: '不要按摩不适区域。', effect: '护理说明' },
  ] }, 'evening')
  assert.equal(page.data.methodText, '按步骤说明操作')
})
