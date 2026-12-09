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
  const customRequire = (id) => {
    if (id.startsWith('.')) {
      const target = path.resolve(path.dirname(abs), id)
      if (fs.existsSync(target + '.ts')) {
        return loadTsModule(path.relative(path.resolve(__dirname, '..'), target + '.ts'))
      }
      if (fs.existsSync(target + '.js')) {
        return localRequire(target + '.js')
      }
    }
    return localRequire(id)
  }
  const fn = new Function('require', 'module', 'exports', outputText)
  fn(customRequire, mod, mod.exports)
  return mod.exports
}

test('pickInitialSkinDiaryRecord prefers today and falls back to latest', () => {
  const sel = loadTsModule('miniprogram/utils/skin-diary-home-selection.ts')
  const today = '2026-11-25'
  const recordsWithToday = [
    { historyRecordId: '1', diaryDate: '2026-11-23', generatedAt: '2026-11-23T10:00:00Z' },
    { historyRecordId: '2', diaryDate: '2026-11-25', generatedAt: '2026-11-25T09:00:00Z' },
  ]
  const pickedToday = sel.pickInitialSkinDiaryRecord(recordsWithToday, today)
  assert.equal(pickedToday.context, 'today')
  assert.equal(pickedToday.record.historyRecordId, '2')

  const recordsNoToday = [
    { historyRecordId: '1', diaryDate: '2026-11-20', generatedAt: '2026-11-20T10:00:00Z' },
    { historyRecordId: '3', diaryDate: '2026-11-23', generatedAt: '2026-11-23T10:00:00Z' },
  ]
  const pickedLatest = sel.pickInitialSkinDiaryRecord(recordsNoToday, today)
  assert.equal(pickedLatest.context, 'latest_fallback')
  assert.equal(pickedLatest.record.historyRecordId, '3')
})

test('hub-tab-nav skips redundant switchTab on same tab, invokes onTabItemReTap, and locks concurrent switches', () => {
  const switched = []
  let pendingComplete = null
  let reTapCount = 0

  global.wx = {
    setStorageSync: () => {},
    getStorageSync: () => 'tok',
    removeStorageSync: () => {},
    showToast: () => {},
    reLaunch: () => {},
    switchTab: (opt) => {
      switched.push(opt.url)
      pendingComplete = opt.complete
    },
  }
  global.getCurrentPages = () => [
    {
      route: 'pages/skin-diary/index',
      onTabItemReTap: () => {
        reTapCount += 1
      },
    },
  ]

  const nav = loadTsModule('miniprogram/utils/hub-tab-nav.ts')

  // 1. Re-tapping current skin-diary tab must NOT invoke wx.switchTab, and must trigger onTabItemReTap
  assert.equal(nav.switchHubTab('/pages/skin-diary/index'), true)
  assert.deepEqual(switched, [])
  assert.equal(reTapCount, 1)

  // 2. Switching to another tab invokes wx.switchTab once; concurrent tap before complete is blocked
  assert.equal(nav.switchHubTab('/pages/deep-report-tab/index'), true)
  assert.equal(nav.switchHubTab('/pages/profile/index'), false)
  assert.deepEqual(switched, ['/pages/deep-report-tab/index'])

  // 3. After complete fires, switching back to skin-diary succeeds cleanly
  pendingComplete()
  global.getCurrentPages = () => [{ route: 'pages/deep-report-tab/index' }]
  assert.equal(nav.switchHubTab('/pages/skin-diary/index'), true)
  assert.deepEqual(switched, ['/pages/deep-report-tab/index', '/pages/skin-diary/index'])
})
