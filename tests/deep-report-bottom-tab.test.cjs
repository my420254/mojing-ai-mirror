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

test('5-tab bottom bar routes Agent|肌肤|报告|护肤|我的 in app.json and hub-tab-nav', () => {
  const appJson = JSON.parse(
    fs.readFileSync(path.resolve(__dirname, '..', 'miniprogram/app.json'), 'utf8'),
  )
  const list = appJson.tabBar.list
  assert.equal(list.length, 5)
  assert.deepEqual(
    list.map((x) => x.pagePath),
    [
      'pages/chat-detail/index',
      'pages/skin-diary/index',
      'pages/deep-report-tab/index',
      'pages/skincare-cabinet/index',
      'pages/profile/index',
    ],
  )

  const switched = []
  global.wx = {
    switchTab: (opt) => switched.push(opt.url),
    reLaunch: () => {},
    showToast: () => {},
    getStorageSync: () => 'tok',
    setStorageSync: () => {},
    removeStorageSync: () => {},
  }
  global.getCurrentPages = () => [{ route: 'pages/chat-detail/index' }]

  const nav = loadTsModule('miniprogram/utils/hub-tab-nav.ts')
  assert.equal(nav.hubTabSelectedForRoute('pages/chat-detail/index'), 0)
  assert.equal(nav.hubTabSelectedForRoute('pages/skin-diary/index'), 1)
  assert.equal(nav.hubTabSelectedForRoute('pages/deep-report-tab/index'), 2)
  assert.equal(nav.hubTabSelectedForRoute('pages/skincare-cabinet/index'), 3)
  assert.equal(nav.hubTabSelectedForRoute('pages/profile/index'), 4)

  assert.equal(nav.switchHubTab('/pages/deep-report-tab/index'), true)
  assert.deepEqual(switched, ['/pages/deep-report-tab/index'])
})
