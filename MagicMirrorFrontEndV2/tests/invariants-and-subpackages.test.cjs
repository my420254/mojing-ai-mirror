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

test('I5-wxml: 全仓 WXML 中所有 <wxs>/<include>/<import> 相对路径必须在物理文件系统存在', () => {
  const root = path.resolve(__dirname, '../miniprogram')
  const walk = (dir) => {
    const out = []
    for (const ent of fs.readdirSync(dir, { withFileTypes: true })) {
      const full = path.join(dir, ent.name)
      if (ent.isDirectory()) out.push(...walk(full))
      else if (ent.isFile() && ent.name.endsWith('.wxml')) out.push(full)
    }
    return out
  }
  const refRe = /<(?:wxs|include|import)\b[^>]*\bsrc=["']([^"']+)["']/g
  const missing = []
  for (const wxmlPath of walk(root)) {
    const content = fs.readFileSync(wxmlPath, 'utf8')
    let m
    while ((m = refRe.exec(content)) !== null) {
      const src = m[1].trim()
      if (!src || src.startsWith('http')) continue
      const target = src.startsWith('/')
        ? path.join(root, src.slice(1))
        : path.resolve(path.dirname(wxmlPath), src)
      if (!fs.existsSync(target)) {
        missing.push(`${path.relative(root, wxmlPath)} -> ${src}`)
      }
    }
  }
  assert.deepEqual(missing, [], `Broken WXML relative references: ${missing.join(', ')}`)

  // 微信 WCC 规范：<include> 会忽略被包含模板里的 <wxs>，因此 templates/*.wxml 严禁含 <wxs> 标签
  const tplDir = path.join(root, 'templates')
  if (fs.existsSync(tplDir)) {
    for (const wxmlPath of walk(tplDir)) {
      const content = fs.readFileSync(wxmlPath, 'utf8')
      assert.ok(!/<wxs\b/.test(content), `Included template must not contain <wxs>: ${path.relative(root, wxmlPath)}`)
    }
  }
})

test('I6-wechat-quality: lazyCodeLoading、隐私合规、分包、图片 <= 200KB、主包无冗余 towxml', () => {
  const root = path.resolve(__dirname, '..')
  const appJson = JSON.parse(fs.readFileSync(path.join(root, 'miniprogram/app.json'), 'utf8'))
  const pkgJson = JSON.parse(fs.readFileSync(path.join(root, 'package.json'), 'utf8'))

  assert.equal(appJson.lazyCodeLoading, 'requiredComponents')
  assert.equal(appJson.__usePrivacyCheck__, true)
  assert.equal(appJson.usingComponents['privacy-popup'], '/components/privacy-popup/index')
  assert.ok(!pkgJson.dependencies.towxml, 'towxml should stay in package-report only, not root dependencies')

  const subRoots = (appJson.subpackages || []).map((s) => s.root)
  assert.ok(subRoots.includes('package-device'), 'package-device subpackage must exist')

  const imgDir = path.join(root, 'miniprogram/assets/images')
  const sumBytes = (dir) => {
    let total = 0
    for (const ent of fs.readdirSync(dir, { withFileTypes: true })) {
      const full = path.join(dir, ent.name)
      if (ent.isDirectory()) total += sumBytes(full)
      else total += fs.statSync(full).size
    }
    return total
  }
  const imgBytes = sumBytes(imgDir)
  assert.ok(imgBytes <= 200 * 1024, `assets/images total ${(imgBytes / 1024).toFixed(1)}KB exceeds 200KB`)
})

test('I7-privacy-auth: onNeedPrivacyAuthorization 队列正确分发并 resolve 同意/拒绝', () => {
  const source = fs.readFileSync(path.resolve(__dirname, '../miniprogram/utils/privacy-auth.ts'), 'utf8')
  const output = ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
  }).outputText
  const exports = {}
  let triggerAuth = null
  const wxMock = {
    getPrivacySetting: ({ success }) => success({ needAuthorization: true, privacyContractName: '《魔镜隐私指引》' }),
    onNeedPrivacyAuthorization: (cb) => { triggerAuth = cb },
  }
  new Function('exports', 'wx', output)(exports, wxMock)

  const seen = []
  const unregister = exports.registerPrivacyPopupListener((name) => seen.push(name))
  assert.equal(typeof triggerAuth, 'function')

  const resolved = []
  triggerAuth((res) => resolved.push(res))
  assert.deepEqual(seen, ['《魔镜隐私指引》'])

  exports.resolvePendingPrivacyAuthorizations('agree', 'privacy-agree-btn')
  assert.deepEqual(resolved, [{ event: 'agree', buttonId: 'privacy-agree-btn' }])

  unregister()
})
