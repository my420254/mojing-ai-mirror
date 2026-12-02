const assert = require('node:assert/strict')
const test = require('node:test')
const { loadTsModule } = require('./_ts-module-loader.cjs')

function createWxMock(overrides = {}) {
  const storage = new Map()
  const requests = []
  const uploads = []
  let seq = 0
  let requestResponder = async () => {
    seq += 1
    const serverTrace = `01938000-0000-7000-8000-00000000000${seq}`
    return {
      statusCode: 200,
      data: JSON.stringify({ code: 0, msg: 'ok', trace_id: serverTrace, data: { ok: true } }),
      header: { 'X-Trace-Id': serverTrace },
    }
  }
  let uploadResponder = async () => {
    seq += 1
    const serverTrace = `01938000-0000-7000-8000-00000000010${seq}`
    return {
      statusCode: 200,
      header: { 'X-Trace-Id': serverTrace },
      data: JSON.stringify({
        code: 0,
        msg: 'ok',
        trace_id: serverTrace,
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
    }
  }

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
      let headersHandler = null
      const task = {
        abort() {},
        onChunkReceived(fn) {
          chunkHandler = fn
        },
        onHeadersReceived(fn) {
          headersHandler = fn
        },
      }
      Promise.resolve(
        requestResponder(
          opts,
          requests.length,
          (buf) => chunkHandler?.({ data: buf }),
          (hdr) => headersHandler?.({ header: hdr }),
        ),
      )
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

function assertNoClientTraceHeader(headers) {
  for (const k of Object.keys(headers || {})) {
    assert.notEqual(k.toLowerCase(), 'x-trace-id', `client must not send ${k}`)
  }
}

test('Single UUIDv7 authority: request() strips client X-Trace-Id and adopts server response X-Trace-Id', async () => {
  const env = createWxMock()
  env.storage.set('token', 'tok-123')
  globalThis.wx = env.wx

  const reqMod = loadTsModule('miniprogram/utils/request.ts', { globals: { wx: env.wx } })
  const r1 = await reqMod.default({
    url: '/mojing/user/profile',
    method: 'GET',
    header: { 'X-Trace-Id': 'client-forged-trace' },
    custom: { showLoading: false, showError: false },
  })
  const r2 = await reqMod.default({
    url: '/mojing/user/profile',
    method: 'GET',
    custom: { showLoading: false, showError: false },
  })

  assert.equal(env.requests.length, 2)
  assertNoClientTraceHeader(env.requests[0].header)
  assertNoClientTraceHeader(env.requests[1].header)
  assert.equal(r1.traceId, '01938000-0000-7000-8000-000000000001')
  assert.equal(r2.traceId, '01938000-0000-7000-8000-000000000002')
})

test('Single UUIDv7 authority: 401 refresh replay never sends client X-Trace-Id and adopts final server UUIDv7', async () => {
  const env = createWxMock()
  env.storage.set('token', 'expired-tok')
  env.storage.set('refresh-token', 'refresh-tok-1')
  globalThis.wx = env.wx

  const finalServerTrace = '01938000-1111-7000-8000-abcdef012345'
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
      header: { 'X-Trace-Id': finalServerTrace },
    }
  })

  const reqMod = loadTsModule('miniprogram/utils/request.ts', { globals: { wx: env.wx } })
  const resp = await reqMod.default({
    url: '/mojing/chat/sessions',
    method: 'GET',
    header: { 'X-Trace-Id': 'spoofed-caller-trace' },
    custom: { showLoading: false, showError: false },
  })

  assert.equal(env.requests.length, 3)
  for (const r of env.requests) {
    assertNoClientTraceHeader(r.header)
  }
  assert.equal(resp.traceId, finalServerTrace)
})

test('Single UUIDv7 authority: SSE chat stream sends zero client X-Trace-Id and records server UUIDv7 from response headers', async () => {
  const env = createWxMock()
  env.storage.set('token', 'tok-sse')
  env.storage.set('refresh-token', 'rt-sse')
  globalThis.wx = env.wx

  const authoritativeSseTrace = '01938000-2222-7000-8000-fedcba987654'
  env.setRequestResponder(async (opts, idx, emitChunk, emitHeaders) => {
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
    emitHeaders({ 'x-trace-id': authoritativeSseTrace })
    const ssePayload =
      `data: ${JSON.stringify({ type: 'chunk', data: { text: '你好' } })}\n\n` +
      `data: ${JSON.stringify({ type: 'done', data: {} })}\n\n`
    const buf = Uint8Array.from(Buffer.from(ssePayload, 'utf8')).buffer
    emitChunk(buf)
    return { statusCode: 200, data: buf, header: { 'X-Trace-Id': authoritativeSseTrace } }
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
  for (const r of env.requests) {
    assertNoClientTraceHeader(r.header)
  }
  assert.equal(diagMod.sseDiag.getLastTraceId(), authoritativeSseTrace)
})

test('Single UUIDv7 authority & G-SEC-03: upload endpoints send zero client X-Trace-Id and cancelMemberAccount calls /mojing/user/cancel', async () => {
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
    header: { 'X-Trace-Id': 'spoofed-upload-trace' },
  })

  assert.equal(env.uploads.length, 6)
  for (const up of env.uploads) {
    assertNoClientTraceHeader(up.header)
  }

  assert.equal(typeof memberMod.cancelMemberAccount, 'function')
  await memberMod.cancelMemberAccount()
  const cancelReq = env.requests.at(-1)
  assert.ok(String(cancelReq.url).endsWith('/api/mojing/user/cancel'))
  assert.equal(cancelReq.method, 'POST')
  assertNoClientTraceHeader(cancelReq.header)
})
