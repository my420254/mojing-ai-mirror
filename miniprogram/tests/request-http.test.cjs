const test = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const vm = require('node:vm')
const ts = require('typescript')

const MINIPROGRAM_ROOT = path.resolve(__dirname, '../miniprogram')

function loadMiniprogramRequestModule({ useLocalPrivateMode = false } = {}) {
  const storage = new Map()
  const wxRequests = []
  const toasts = []
  const loadings = []
  const navigations = []
  let requestResponder = async () => ({ statusCode: 200, data: { code: 0, msg: 'ok', data: {} }, header: {} })

  const wxMock = {
    getStorageSync(key) {
      return storage.has(key) ? storage.get(key) : ''
    },
    setStorageSync(key, val) {
      storage.set(key, val)
    },
    removeStorageSync(key) {
      storage.delete(key)
    },
    showLoading(opts) {
      loadings.push({ type: 'show', title: opts?.title })
    },
    hideLoading() {
      loadings.push({ type: 'hide' })
    },
    showToast(opts) {
      toasts.push(opts)
    },
    navigateTo(opts) {
      navigations.push({ type: 'navigateTo', url: opts?.url })
    },
    redirectTo(opts) {
      navigations.push({ type: 'redirectTo', url: opts?.url })
    },
    getAccountInfoSync() {
      return { miniProgram: { envVersion: 'develop' } }
    },
    getDeviceInfo() {
      return { platform: 'devtools' }
    },
    onAppHide() {},
    onAppShow() {},
    onNetworkStatusChange() {},
    getNetworkType({ success } = {}) {
      success?.({ networkType: 'wifi' })
    },
    request(opts) {
      wxRequests.push({
        url: opts.url,
        method: opts.method,
        data: opts.data,
        header: { ...(opts.header || {}) },
        timeout: opts.timeout,
      })
      Promise.resolve(requestResponder(opts, wxRequests.length))
        .then((res) => {
          opts.success?.(res)
          opts.complete?.(res)
        })
        .catch((err) => {
          opts.fail?.(err)
          opts.complete?.(err)
        })
      return { abort() {} }
    },
  }

  // miniprogram-network-life-cycle reads global wx on module load
  globalThis.wx = wxMock

  const moduleCache = new Map()

  function resolveFile(fromDir, spec) {
    const base = path.resolve(fromDir, spec)
    const candidates = [base, `${base}.ts`, `${base}.js`, path.join(base, 'index.ts'), path.join(base, 'index.js')]
    return candidates.find((p) => fs.existsSync(p) && fs.statSync(p).isFile())
  }

  function loadModule(filePath) {
    if (moduleCache.has(filePath)) return moduleCache.get(filePath).exports

    const mod = { exports: {} }
    moduleCache.set(filePath, mod)

    let code = fs.readFileSync(filePath, 'utf8')
    if (filePath.endsWith('.ts')) {
      code = ts.transpileModule(code, {
        compilerOptions: {
          module: ts.ModuleKind.CommonJS,
          target: ts.ScriptTarget.ES2020,
          esModuleInterop: true,
        },
        fileName: filePath,
      }).outputText
    }

    const dir = path.dirname(filePath)
    const localRequire = (spec) => {
      if (spec.startsWith('.')) {
        const target = resolveFile(dir, spec)
        if (!target) throw new Error(`Cannot resolve ${spec} from ${filePath}`)
        if (useLocalPrivateMode && target.endsWith(path.join('config', 'api.ts'))) {
          const apiExports = loadModule(target)
          return { ...apiExports, USE_LOCAL_PRIVATE_MODE: true }
        }
        return loadModule(target)
      }
      return require(spec)
    }

    const wrapped = new vm.Script(`(function(exports, require, module, __filename, __dirname){${code}\n})`, {
      filename: filePath,
    })
    const fn = wrapped.runInContext(
      vm.createContext({
        wx: wxMock,
        getCurrentPages: () => [{ route: 'pages/chat-detail/index', options: {} }],
        console,
        setTimeout,
        clearTimeout,
        Promise,
        Date,
        Error,
        JSON,
        encodeURIComponent,
        decodeURIComponent,
        Uint8Array,
      }),
    )
    fn(mod.exports, localRequire, mod, filePath, dir)
    return mod.exports
  }

  let uploadResponder = null
  wxMock.uploadFile = (opts) => {
    Promise.resolve(uploadResponder ? uploadResponder(opts) : { statusCode: 200, data: '{}' })
      .then((res) => opts.success?.(res))
      .catch((err) => opts.fail?.(err))
  }

  const requestMod = loadModule(path.join(MINIPROGRAM_ROOT, 'utils/request.ts'))
  return {
    requestMod,
    loadModule: (relPath) => loadModule(path.join(MINIPROGRAM_ROOT, relPath)),
    storage,
    wxRequests,
    toasts,
    loadings,
    navigations,
    setResponder(fn) {
      requestResponder = fn
    },
    setUploadResponder(fn) {
      uploadResponder = fn
    },
  }
}

test.after(() => {
  delete globalThis.wx
})

test('Http transformSend injects auth/platform/tenant/ngrok headers and serializes params cleanly', async () => {
  const env = loadMiniprogramRequestModule()
  const { default: request, setHttpBaseUrl, setDefaultTenantId } = env.requestMod

  setHttpBaseUrl('https://demo.ngrok-free.app/')
  setDefaultTenantId('42')
  env.storage.set('token', 'tok_initial_123')

  env.setResponder(async () => ({
    statusCode: 200,
    data: JSON.stringify({ code: 0, msg: 'ok', data: { items: [1] } }),
    header: {},
  }))

  const res = await request({
    url: '/mojing/tasks',
    method: 'GET',
    params: { page: 2, status: 'done', empty: undefined },
    custom: { showLoading: false, showError: false },
  })

  assert.equal(res.code, 0)
  assert.deepEqual(res.data, { items: [1] })
  assert.equal(env.wxRequests.length, 1)

  const sent = env.wxRequests[0]
  assert.equal(sent.url, 'https://demo.ngrok-free.app/api/mojing/tasks?page=2&status=done')
  assert.equal(sent.method, 'GET')
  assert.equal(sent.data, undefined)
  assert.equal(sent.header.Authorization, 'Bearer tok_initial_123')
  assert.equal(sent.header['tenant-id'], '42')
  assert.equal(sent.header.platform, 'WechatMiniProgram')
  assert.equal(sent.header.terminal, '10')
  assert.equal(sent.header['ngrok-skip-browser-warning'], 'true')
})

test('Single-flight concurrent 401 and business code 61 trigger refresh once and replay both with new token', async () => {
  const env = loadMiniprogramRequestModule()
  const { default: request, setHttpBaseUrl } = env.requestMod
  setHttpBaseUrl('http://127.0.0.1:8000')

  env.storage.set('token', 'expired_token')
  env.storage.set('refresh-token', 'refresh_xyz')

  let refreshCount = 0
  env.setResponder(async (opts) => {
    if (opts.url.endsWith('/mojing/auth/refresh')) {
      refreshCount++
      await new Promise((r) => setTimeout(r, 15))
      return {
        statusCode: 200,
        data: JSON.stringify({
          code: 0,
          msg: 'ok',
          data: { accessToken: 'fresh_token_999', refreshToken: 'refresh_new_999' },
        }),
        header: {},
      }
    }

    const authHeader = opts.header?.Authorization || opts.header?.authorization
    if (authHeader === 'Bearer expired_token') {
      if (opts.url.includes('/tasks')) {
        return {
          statusCode: 401,
          data: JSON.stringify({ code: 61, msg: 'token expired', data: null }),
          header: {},
        }
      }
      return {
        statusCode: 200,
        data: JSON.stringify({ code: 61, msg: 'AUTH_TOKEN_EXPIRED', data: null }),
        header: {},
      }
    }

    if (authHeader === 'Bearer fresh_token_999') {
      return {
        statusCode: 200,
        data: JSON.stringify({ code: 0, msg: 'ok', data: { replayed: opts.url } }),
        header: {},
      }
    }

    return { statusCode: 500, data: '{}', header: {} }
  })

  const [r1, r2] = await Promise.all([
    request({ url: '/mojing/tasks', method: 'GET', custom: { showLoading: false, showError: false } }),
    request({ url: '/mojing/user/profile', method: 'GET', custom: { showLoading: false, showError: false } }),
  ])

  assert.equal(refreshCount, 1, 'concurrent auth failures must coalesce onto a single /mojing/auth/refresh call')
  assert.equal(r1.code, 0)
  assert.equal(r2.code, 0)
  assert.match(String(r1.data.replayed), /\/mojing\/tasks$/)
  assert.match(String(r2.data.replayed), /\/mojing\/user\/profile$/)
  assert.equal(env.storage.get('token'), 'fresh_token_999')
  assert.equal(env.storage.get('refresh-token'), 'refresh_new_999')
})

test('Ngrok HTML response is rejected explicitly instead of crashing JSON consumer', async () => {
  const env = loadMiniprogramRequestModule()
  const { default: request, setHttpBaseUrl } = env.requestMod
  setHttpBaseUrl('http://127.0.0.1:8000')
  env.storage.set('token', 'valid_tok')

  env.setResponder(async () => ({
    statusCode: 200,
    data: '<!DOCTYPE html><html><body>ngrok interstitial</body></html>',
    header: { 'content-type': 'text/html' },
  }))

  await assert.rejects(
    () => request({ url: '/mojing/tasks', method: 'GET', custom: { showLoading: false, showError: false } }),
    (err) => err instanceof Error && err.message.includes('响应为 HTML 而非 JSON'),
  )
})

test('HTTP error status codes map to Chinese messages and honor server msg toast', async () => {
  const env = loadMiniprogramRequestModule()
  const { default: request, setHttpBaseUrl } = env.requestMod
  setHttpBaseUrl('http://127.0.0.1:8000')
  env.storage.set('token', 'valid_tok')

  env.setResponder(async (opts) => {
    if (opts.url.includes('/rate-limited')) {
      return { statusCode: 429, data: JSON.stringify({ code: 300, msg: '触发限流' }), header: {} }
    }
    return { statusCode: 500, data: 'internal server error', header: {} }
  })

  await assert.rejects(
    () => request({ url: '/rate-limited', method: 'GET', custom: { showLoading: false, showError: true } }),
    (err) => err instanceof Error && err.message.includes('请求频繁, 请稍后再访问（HTTP 429）'),
  )
  assert.equal(env.toasts[0]?.title, '触发限流')

  await assert.rejects(
    () => request({ url: '/boom', method: 'GET', custom: { showLoading: false, showError: true } }),
    (err) => err instanceof Error && err.message.includes('服务器开小差啦,请稍后再试~（HTTP 500）'),
  )
  assert.equal(env.toasts[1]?.title, '服务器开小差啦,请稍后再试~')
})

test('USE_LOCAL_PRIVATE_MODE routes directly to mocks/local-private-mock without wx.request', async () => {
  const env = loadMiniprogramRequestModule({ useLocalPrivateMode: true })
  const { default: request } = env.requestMod

  const res = await request({
    url: '/mojing/skincare-cabinet/products',
    method: 'GET',
    custom: { showLoading: false },
  })

  assert.equal(env.wxRequests.length, 0)
  assert.equal(res.code, 0)
  assert.ok(Array.isArray(res.data?.list))
  assert.ok(res.data.list.length >= 1)
})

test('request closes loading before showing error toast and never calls hideLoading twice', async () => {
  const env = loadMiniprogramRequestModule()
  const { default: request, setHttpBaseUrl } = env.requestMod
  setHttpBaseUrl('http://127.0.0.1:8000')
  env.storage.set('token', 'valid_tok')

  const ops = []
  const origShowLoading = globalThis.wx.showLoading
  const origHideLoading = globalThis.wx.hideLoading
  const origShowToast = globalThis.wx.showToast
  globalThis.wx.showLoading = (o) => { ops.push('showLoading'); origShowLoading(o) }
  globalThis.wx.hideLoading = () => { ops.push('hideLoading'); origHideLoading() }
  globalThis.wx.showToast = (o) => { ops.push('showToast'); origShowToast(o) }

  env.setResponder(async () => ({ statusCode: 500, data: JSON.stringify({ code: 500, msg: '服务异常' }), header: {} }))

  await assert.rejects(
    () => request({ url: '/boom', method: 'GET', custom: { showLoading: true, showError: true } }),
    /HTTP 500/,
  )
  assert.deepEqual(ops, ['showLoading', 'hideLoading', 'showToast'])
})

test('uploadInfraFile targets /mojing/media/assets/upload and unwraps stable_url/asset.media_url, and notify uses /mojing/user/message-notify', async () => {
  const env = loadMiniprogramRequestModule()
  const { setHttpBaseUrl } = env.requestMod
  setHttpBaseUrl('http://127.0.0.1:8000')
  env.storage.set('token', 'valid_tok')

  const { uploadInfraFile, getMemberUserInfo } = env.loadModule('api/member-user.ts')
  const { syncMessageNotifyEnabled } = env.loadModule('api/notify.ts')

  let seenUpload
  env.setUploadResponder((opts) => {
    seenUpload = opts
    return {
      statusCode: 200,
      data: JSON.stringify({
        code: 0,
        msg: '操作成功',
        data: {
          stable_url: 'http://127.0.0.1:8000/media/assets/asset-skincare-1',
          asset: { asset_id: 'asset-skincare-1', media_url: 'http://127.0.0.1:8000/media/assets/asset-skincare-1' },
        },
      }),
    }
  })

  const upRes = await uploadInfraFile({ filePath: 'http://tmp/cream.jpg', directory: 'skincare' })
  assert.match(seenUpload.url, /\/api\/mojing\/media\/assets\/upload$/)
  assert.equal(seenUpload.formData.source_type, 'app_cabinet_upload')
  assert.equal(upRes.code, 0)
  assert.equal(upRes.data, 'http://127.0.0.1:8000/media/assets/asset-skincare-1')

  env.setResponder(async (opts) => {
    if (opts.url.endsWith('/api/mojing/user/message-notify')) {
      return { statusCode: 200, data: JSON.stringify({ code: 0, data: { subscribe_message_notify: true } }), header: {} }
    }
    if (opts.url.endsWith('/api/mojing/user/profile')) {
      return {
        statusCode: 200,
        data: JSON.stringify({
          code: 0,
          data: {
            user_id: 'u-1',
            profile: { nickname: 'Tester', avatar_url: '', subscribe_message_notify: true },
            identity_summary: { mobile_masked: '138****0000' },
          },
        }),
        header: {},
      }
    }
    return { statusCode: 404, data: '{}', header: {} }
  })

  const notifyRes = await syncMessageNotifyEnabled(true)
  assert.equal(notifyRes.code, 0)
  assert.match(env.wxRequests[0].url, /\/api\/mojing\/user\/message-notify$/)
  assert.equal(env.wxRequests[0].method, 'PUT')

  const profileRes = await getMemberUserInfo()
  assert.equal(profileRes.code, 0)
  assert.equal(profileRes.data.subscribeMessageNotify, true)
})

test('auth refresh omits expired Authorization header, persists nested user info, and rejects with Error on 401 expiry', async () => {
  const env = loadMiniprogramRequestModule()
  const { default: request, setHttpBaseUrl } = env.requestMod
  setHttpBaseUrl('http://127.0.0.1:8000')

  env.storage.set('token', 'expired_tok')
  env.storage.set('refresh-token', 'ref_tok_1')

  let refreshHeaderAuth
  env.setResponder(async (opts) => {
    if (opts.url.endsWith('/mojing/auth/login')) {
      return {
        statusCode: 200,
        data: JSON.stringify({
          code: 0,
          data: {
            access_token: 'nested_tok',
            refresh_token: 'nested_ref',
            user: { user_id: 42, nickname: '小镜', avatar_url: 'https://img.local/a.png' },
          },
        }),
        header: {},
      }
    }
    if (opts.url.endsWith('/mojing/auth/refresh')) {
      refreshHeaderAuth = opts.header?.Authorization || opts.header?.authorization
      return { statusCode: 401, data: JSON.stringify({ code: 61, msg: 'refresh expired' }), header: {} }
    }
    return { statusCode: 401, data: JSON.stringify({ code: 61, msg: 'token expired' }), header: {} }
  })

  await request({ url: '/mojing/auth/login', method: 'POST', data: {}, custom: { showLoading: false, showError: false } })
  const userInfo = env.storage.get('userInfo')
  assert.equal(userInfo.userId, 42)
  assert.equal(userInfo.nickname, '小镜')
  assert.equal(userInfo.avatar, 'https://img.local/a.png')

  await assert.rejects(
    () => request({ url: '/mojing/tasks', method: 'GET', custom: { showLoading: false, showError: false } }),
    (err) => err instanceof Error && err.code === 401 && err.msg.includes('登陆已过期'),
  )
  assert.equal(refreshHeaderAuth, undefined, 'refresh request must not send expired Authorization header')
})
