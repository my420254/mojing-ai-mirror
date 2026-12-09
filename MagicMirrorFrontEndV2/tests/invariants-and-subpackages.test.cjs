const test = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const ts = require('typescript')

test('I5: app.json 必须启用独立 subpackages 且不含已清理的 3 个孤儿页', () => {
  const appJson = JSON.parse(
    fs.readFileSync(path.resolve(__dirname, '../miniprogram/app.json'), 'utf8'),
  )
  assert.ok(Array.isArray(appJson.subpackages) && appJson.subpackages.length >= 3, 'subpackages missing')
  const roots = new Set(appJson.subpackages.map((sp) => sp.root))
  for (const required of ['package-scan', 'package-profile', 'package-report']) {
    assert.ok(roots.has(required), `missing subpackage root: ${required}`)
  }
  const allMainPages = new Set(appJson.pages || [])
  for (const orphan of [
    'pages/skincare-cabinet/product-list/index',
    'pages/skin-diary-history-detail/index',
    'pages/skin-diary-entry/index',
  ]) {
    assert.ok(!allMainPages.has(orphan), `orphan page still registered: ${orphan}`)
  }
})

test('I4: sse-stream 在 onHttpError 返回 true 时必须 resolve 而不永久悬空 Promise', async () => {
  const source = fs.readFileSync(path.resolve(__dirname, '../miniprogram/utils/sse-stream.ts'), 'utf8')
  const output = ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
  }).outputText
  const exports = {}
  const wxMock = {
    request(opts) {
      queueMicrotask(() => opts.success({ statusCode: 429, data: '' }))
      return { abort() {}, onChunkReceived() {} }
    },
  }
  const fakeReq = (id) => {
    if (id.includes('eventsource-parser')) {
      return { createParser: () => ({ feed() {} }) }
    }
    return {}
  }
  new Function('require', 'exports', 'wx', output)(fakeReq, exports, wxMock)

  let handled = false
  await exports.executeWxSseRequest({
    url: 'http://127.0.0.1:8000/test',
    data: {},
    getHeaders: () => ({}),
    onEvent: () => {},
    onHttpError: (code) => {
      handled = code === 429
      return true
    },
  })
  assert.equal(handled, true)
})

test('I4: sse-stream 在 onChunkReceived 抛错时必须调用 task.abort() 防止二次回调', async () => {
  const source = fs.readFileSync(path.resolve(__dirname, '../miniprogram/utils/sse-stream.ts'), 'utf8')
  const output = ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
  }).outputText
  const exports = {}
  let aborted = false
  const wxMock = {
    request() {
      return {
        abort() { aborted = true },
        onChunkReceived(cb) {
          queueMicrotask(() => cb({ data: 'not-an-arraybuffer' }))
        },
      }
    },
  }
  const fakeReq = (id) => {
    if (id.includes('eventsource-parser')) {
      return { createParser: () => ({ feed() {} }) }
    }
    return {}
  }
  new Function('require', 'exports', 'wx', output)(fakeReq, exports, wxMock)

  await assert.rejects(
    exports.executeWxSseRequest({
      url: 'http://127.0.0.1:8000/test',
      data: {},
      getHeaders: () => ({}),
      onEvent: () => {},
    }),
    /ArrayBuffer/,
  )
  assert.equal(aborted, true)
})
