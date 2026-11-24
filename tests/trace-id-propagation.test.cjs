const assert = require('node:assert/strict')
const test = require('node:test')
const { loadTsModule } = require('./_ts-module-loader.cjs')

const TRACE_ID_PATTERN = /^[A-Za-z0-9_-]{16,64}$/

function createWxMock(overrides = {}) {
  const storage = new Map()
  const requests = []
  const uploads = []
  let requestResponder = async () => ({
    statusCode: 200,
    data: JSON.stringify({ code: 0, msg: 'ok', data: { ok: true } }),
    header: {},
  })
  let uploadResponder = async () => ({
    statusCode: 200,
    data: JSON.stringify({
      code: 0,
      msg: 'ok',
      data: {
        doc_id: 'doc-1',
        doc_name: 'patch.pdf',
        status: 'completed',
        id: 'prod-1',
        version: 1,
        result: {
          asset_id: 'asset-1',
          stable_url: 'https://cdn.example/avatar.jpg',
        },
      },
    }),
  })

  const wx = {
    getStorageSync(key) {
      return storage.has(key) ? storage.get(key) : ''
    },
    setStorageSync(key, val) {
      storage.set(key, val)
    },
    removeStorageSync(key) {
      storage.delete(key)
    },
    showLoading() {},
    hideLoading() {},
    showToast() {},
    navigateTo() {},
    redirectTo() {},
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
      const record = {
        url: opts.url,
        method: opts.method,
        data: opts.data,
        header: { ...(opts.header || {}) },
      }
      requests.push(record)
      let chunkHandler = null
      const task = {
        abort() {},
        onChunkReceived(fn) {
          chunkHandler = fn
        },
      }
      Promise.resolve(requestResponder(opts, requests.length, (buf) => chunkHandler?.({ data: buf })))
        .then((res) => {
          opts.success?.(res)
          opts.complete?.(res)
        })
        .catch((err) => {
          opts.fail?.(err)
          opts.complete?.(err)
        })
      return task
    },
    uploadFile(opts) {
      uploads.push({
        url: opts.url,
        filePath: opts.filePath,
        name: opts.name,
        header: { ...(opts.header || {}) },
        formData: { ...(opts.formData || {}) },
      })
      Promise.resolve(uploadResponder(opts, uploads.length))
        .then((res) => opts.success?.(res))
        .catch((err) => opts.fail?.(err))
      return { abort() {} }
    },
    ...overrides,
  }

  return {
    wx,
    storage,
    requests,
    uploads,
    setRequestResponder(fn) {
      requestResponder = fn
    },
    setUploadResponder(fn) {
      uploadResponder = fn
    },
  }
}

test('G-DATA-03: request() auto-injects unique high-entropy X-Trace-Id and exposes traceId on response', async () => {
  const env = createWxMock()
  env.storage.set('token', 'tok-123')
  globalThis.wx = env.wx

  const reqMod = loadTsModule('miniprogram/utils/request.ts', { globals: { wx: env.wx } })
  const r1 = await reqMod.default({
    url: '/mojing/user/profile',
    method: 'GET',
    custom: { showLoading: false, showError: false },
  })
  const r2 = await reqMod.default({
    url: '/mojing/user/profile',
    method: 'GET',
    custom: { showLoading: false, showError: false },
  })

  assert.equal(env.requests.length, 2)
  const trace1 = env.requests[0].header['X-Trace-Id']
  const trace2 = env.requests[1].header['X-Trace-Id']
  assert.match(String(trace1 || ''), TRACE_ID_PATTERN)
  assert.match(String(trace2 || ''), TRACE_ID_PATTERN)
  assert.notEqual(trace1, trace2)
  assert.equal(r1.traceId, trace1)
  assert.equal(r2.traceId, trace2)
})

test('G-DATA-03: request() preserves caller-supplied X-Trace-Id verbatim and keeps same X-Trace-Id on 401 replay', async () => {
  const env = createWxMock()
  env.storage.set('token', 'expired-tok')
  env.storage.set('refresh-token', 'refresh-tok-1')
  globalThis.wx = env.wx

  env.setRequestResponder(async (opts, idx) => {
    if (idx === 1) {
      return { statusCode: 401, data: JSON.stringify({ code: 401, msg: 'expired' }), header: {} }
    }
    if (String(opts.url).includes('/mojing/auth/refresh')) {
      return {
        statusCode: 200,
        data: JSON.stringify({
          code: 0,
          msg: 'ok',
          data: { result: { access_token: 'fresh-tok', refresh_token: 'refresh-tok-2' } },
        }),
        header: {},
      }
    }
    return {
      statusCode: 200,
      data: JSON.stringify({ code: 0, msg: 'ok', data: { ok: true } }),
      header: { 'X-Trace-Id': opts.header['X-Trace-Id'] },
    }
  })

  const reqMod = loadTsModule('miniprogram/utils/request.ts', { globals: { wx: env.wx } })
  const explicitTrace = 'trace-g-data-03-caller-0001'
  const resp = await reqMod.default({
    url: '/mojing/chat/sessions',
    method: 'GET',
    header: { 'X-Trace-Id': explicitTrace },
    custom: { showLoading: false, showError: false },
  })

  assert.equal(env.requests.length, 3)
  assert.equal(env.requests[0].header['X-Trace-Id'], explicitTrace)
  assert.equal(env.requests[2].header['X-Trace-Id'], explicitTrace)
  assert.equal(resp.traceId, explicitTrace)
})

test('G-DATA-03: SSE chat stream injects stable X-Trace-Id across retry and records diagnostics traceId', async () => {
  const env = createWxMock()
  env.storage.set('token', 'tok-sse')
  env.storage.set('refresh-token', 'rt-sse')
  globalThis.wx = env.wx

  env.setRequestResponder(async (opts, idx, emitChunk) => {
    if (idx === 1) {
      return { statusCode: 401, data: '', header: {} }
    }
    if (String(opts.url).includes('/mojing/auth/refresh')) {
      return {
        statusCode: 200,
        data: JSON.stringify({
          code: 0,
          msg: 'ok',
          data: { result: { access_token: 'tok-sse-fresh', refresh_token: 'rt-sse-2' } },
        }),
        header: {},
      }
    }
    const ssePayload =
      `data: ${JSON.stringify({ type: 'chunk', data: { text: '你好' } })}\n\n` +
      `data: ${JSON.stringify({ type: 'done', data: {} })}\n\n`
    const buf = Uint8Array.from(Buffer.from(ssePayload, 'utf8')).buffer
    emitChunk(buf)
    return { statusCode: 200, data: buf, header: {} }
  })

  const diagMod = loadTsModule('miniprogram/utils/sse-diagnostics.ts', { globals: { wx: env.wx } })
  const chatMod = loadTsModule('miniprogram/api/chat.ts', {
    globals: { wx: env.wx },
    mocks: {
      'miniprogram/utils/sse-diagnostics.ts': diagMod,
    },
  })

  const chunks = []
  await chatMod.ChatApi.sendMessageStream(
    { sessionId: 'sess-trace-1', messageType: 'text', content: '测试', userLocation: null },
    { onData: (c) => chunks.push(c) },
  )

  assert.deepEqual(chunks, ['你好'])
  assert.equal(env.requests.length, 3)
  const firstSseTrace = env.requests[0].header['X-Trace-Id']
  const replayedSseTrace = env.requests[2].header['X-Trace-Id']
  assert.match(String(firstSseTrace || ''), TRACE_ID_PATTERN)
  assert.equal(replayedSseTrace, firstSseTrace)
  assert.equal(diagMod.sseDiag.getLastTraceId(), firstSseTrace)
})

test('G-DATA-03 & G-SEC-03: all upload endpoints inject X-Trace-Id and cancelMemberAccount calls /mojing/user/cancel', async () => {
  const env = createWxMock()
  env.storage.set('token', 'tok-upload')
  globalThis.wx = env.wx

  const chatMod = loadTsModule('miniprogram/api/chat.ts', { globals: { wx: env.wx } })
  const memberMod = loadTsModule('miniprogram/api/member-user.ts', { globals: { wx: env.wx } })
  const docsMod = loadTsModule('miniprogram/api/personal-docs.ts', { globals: { wx: env.wx } })
  const cabMod = loadTsModule('miniprogram/api/skincare-cabinet.ts', { globals: { wx: env.wx } })
  const signedUploadMod = require('../miniprogram/utils/signed-media-upload.js')

  await chatMod.ChatApi.uploadImage({ filePath: 'wxfile://tmp/chat.jpg', sessionId: 's1' })
  await memberMod.uploadMemberAvatar('wxfile://tmp/avatar.jpg')
  await memberMod.uploadInfraFile({ filePath: 'wxfile://tmp/cab.jpg', directory: 'skincare' })
  await docsMod.uploadPersonalDocFile('wxfile://tmp/patch.pdf', 'patch.pdf')
  await cabMod.SkincareCabinetApi.recognizeProduct('wxfile://tmp/prod.jpg')
  await signedUploadMod.uploadLocalFileToApi({
    wxApi: env.wx,
    filePath: 'wxfile://tmp/direct.jpg',
    url: 'https://example.test/api/mojing/media/assets/upload',
  })

  assert.equal(env.uploads.length, 6)
  const seen = new Set()
  for (const up of env.uploads) {
    const tid = up.header['X-Trace-Id']
    assert.match(String(tid || ''), TRACE_ID_PATTERN)
    seen.add(tid)
  }
  assert.equal(seen.size, 6)

  assert.equal(typeof memberMod.cancelMemberAccount, 'function')
  await memberMod.cancelMemberAccount()
  const cancelReq = env.requests.at(-1)
  assert.ok(String(cancelReq.url).endsWith('/api/mojing/user/cancel'))
  assert.equal(cancelReq.method, 'POST')
  assert.match(String(cancelReq.header['X-Trace-Id'] || ''), TRACE_ID_PATTERN)
})
