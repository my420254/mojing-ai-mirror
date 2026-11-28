const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const test = require('node:test')
const ts = require('typescript')

function transpileTsFile(filePath, mocks = {}) {
  const source = fs.readFileSync(filePath, 'utf8')
  const output = ts.transpileModule(source, {
    compilerOptions: {
      esModuleInterop: true,
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2020,
    },
  }).outputText
  const localRequire = (id) => {
    if (mocks[id]) return mocks[id]
    if (id.startsWith('.')) {
      const resolved = path.resolve(path.dirname(filePath), id)
      const tsPath = resolved.endsWith('.ts') ? resolved : `${resolved}.ts`
      if (fs.existsSync(tsPath)) {
        return transpileTsFile(tsPath, mocks)
      }
    }
    return require(id)
  }
  const mod = { exports: {} }
  new Function('require', 'module', 'exports', output)(localRequire, mod, mod.exports)
  return mod.exports
}

function loadChatApi(overrides = {}) {
  const filename = require.resolve('../miniprogram/api/chat.ts')
  const request = Object.assign(() => Promise.resolve({}), {
    HTTP_API_PATH: '/api',
    HTTP_BASE_URL: 'https://example.test',
    PLATFORM_HEADER: 'X-Platform',
    TERMINAL_WECHAT_MINI_PROGRAM: 'wechat_mini_program',
    getAccessToken: overrides.getAccessToken || (() => 'token'),
    getNgrokInterstitialBypassHeaders: () => ({}),
    getTenantId: () => '1',
    normalizeBearer: (token) => {
      const trimmed = String(token || '').trim()
      if (!trimmed) return ''
      return trimmed.startsWith('Bearer ') ? trimmed : `Bearer ${trimmed}`
    },
    refreshAccessTokenForRequest: overrides.refreshAccessTokenForRequest || (async () => false),
    resolveRequestUrl: (url) => {
      const raw = String(url || '')
      if (/^https?:\/\//i.test(raw)) return raw
      const normalizedPath = raw.startsWith('/') ? raw : `/${raw}`
      return `https://example.test/api${normalizedPath}`
    },
    shouldRefreshAccessToken: (code) => code === 401 || code === 61,
  })
  const mocks = {
    '../config/api': {
      USE_LOCAL_PRIVATE_MODE: false,
      LOCAL_AGENT_INGRESS_URL: 'http://127.0.0.1:8003/agent/ingress',
    },
    '../utils/request': { __esModule: true, default: request, ...request },
    '../utils/sse-diagnostics': {
      sseDiag: {
        markFirstRawChunk() {},
        recordRawChunk() {},
      },
    },
    '../utils/signed-media-upload': {
      uploadLocalFileToApi: async () => ({}),
    },
  }
  return transpileTsFile(filename, mocks)
}

function bytes(text) {
  return Uint8Array.from(Buffer.from(text, 'utf8')).buffer
}

function event(type, text, source = 'main_agent') {
  const data = type === 'chunk'
    ? { text, source }
    : { current_state: 'expert' }
  return `data: ${JSON.stringify({ type, node: 'expert', data })}\n\n`
}

test('Mojing SSE preserves newline-only Agent chunks', () => {
  const { parseAndEmitSse } = loadChatApi()
  const received = []
  let done = 0
  const raw =
    event('chunk', '第一段') +
    event('chunk', '\n') +
    event('chunk', '第二段') +
    event('done')

  const tail = parseAndEmitSse(raw, (chunk) => received.push(chunk), () => {
    done += 1
  })

  assert.equal(tail, '')
  assert.deepEqual(received, ['第一段', '\n', '第二段'])
  assert.equal(done, 1)
})

test('chunked WeChat response is not replayed from success.res.data', async () => {
  const { ChatApi } = loadChatApi()
  const received = []
  let done = 0
  let requestOptions
  let chunkHandler
  global.wx = {
    request(options) {
      requestOptions = options
      return {
        abort() {},
        onChunkReceived(handler) {
          chunkHandler = handler
        },
      }
    },
  }

  const raw = event('chunk', '只应出现一次') + event('done')
  const pending = ChatApi.sendMessageStream(
    { sessionId: 'session-1', messageType: 'text', content: 'hello' },
    {
      onData: (chunk) => received.push(chunk),
      onDone: () => {
        done += 1
      },
    },
  )

  chunkHandler({ data: bytes(raw) })
  requestOptions.success({ statusCode: 200, data: bytes(raw) })
  await pending

  assert.deepEqual(received, ['只应出现一次'])
  assert.equal(done, 1)
  delete global.wx
})

test('G-LOC-01: non-weather chat never calls wx.getLocation, and weather chat only calls it silently when pre-authorized', async () => {
  const { ChatApi } = loadChatApi()
  let requestSent = false
  let locationRequested = false
  let requestOptions
  let chunkHandler

  global.wx = {
    getSetting({ success }) {
      success({ authSetting: { 'scope.userLocation': false } })
    },
    getLocation() {
      locationRequested = true
    },
    request(options) {
      requestSent = true
      requestOptions = options
      return {
        abort() {},
        onChunkReceived(handler) {
          chunkHandler = handler
        },
      }
    },
  }

  // 1. Non-weather chat: 0 wx.getLocation calls
  const raw = event('chunk', '立即发出') + event('done')
  const pending = ChatApi.sendMessageStream(
    { sessionId: 'session-1', messageType: 'text', content: '我最近脸颊泛红怎么办' },
    { onData() {}, onDone() {} },
  )

  assert.equal(locationRequested, false)
  assert.equal(requestSent, true)
  chunkHandler({ data: bytes(raw) })
  requestOptions.success({ statusCode: 200, data: bytes(raw) })
  await pending

  // 2. Weather chat without scope.userLocation: still 0 wx.getLocation calls
  requestSent = false
  const pendingWeatherUnauth = ChatApi.sendMessageStream(
    { sessionId: 'session-1', messageType: 'text', content: '今天紫外线强吗' },
    { onData() {}, onDone() {} },
  )
  await new Promise((r) => setTimeout(r, 10))
  assert.equal(locationRequested, false)
  assert.equal(requestSent, true)
  chunkHandler({ data: bytes(raw) })
  requestOptions.success({ statusCode: 200, data: bytes(raw) })
  await pendingWeatherUnauth

  // 3. Weather chat with pre-authorized scope.userLocation: calls wx.getLocation without blocking HTTP
  requestSent = false
  global.wx.getSetting = ({ success }) => {
    success({ authSetting: { 'scope.userLocation': true } })
  }
  const pendingWeatherAuth = ChatApi.sendMessageStream(
    { sessionId: 'session-1', messageType: 'text', content: '今天天气怎么样' },
    { onData() {}, onDone() {} },
  )
  await new Promise((r) => setTimeout(r, 10))
  assert.equal(locationRequested, true)
  delete global.wx
  await Promise.race([pendingWeatherAuth.catch(() => {}), new Promise((r) => setTimeout(r, 20))])
})

test('SSE handles CRLF frames, keepalive comments, split UTF-8 multi-byte emoji chunks, and partial tail', async () => {
  const { ChatApi, parseAndEmitSse, createUtf8StreamDecoder } = loadChatApi()
  const received = []
  let done = 0
  const crlfWithComments =
    ': heartbeat\r\n' +
    'retry: 3000\r\n\r\n' +
    'event: chunk\r\n' +
    'data: {"type":"chunk","data":{"text":"你好🙂"}}\r\n\r\n' +
    'data: partial-without-terminator'

  const tail = parseAndEmitSse(crlfWithComments, (chunk) => received.push(chunk), () => {
    done += 1
  })
  assert.deepEqual(received, ['你好🙂'])
  assert.equal(done, 0)
  assert.equal(tail, 'data: partial-without-terminator')

  // Split a 4-byte emoji mid-sequence across chunk callbacks
  const utf8 = createUtf8StreamDecoder()
  const encoded = Buffer.from('肌肤✨', 'utf8')
  const partA = encoded.subarray(0, 7)
  const partB = encoded.subarray(7)
  assert.equal(utf8.decode(partA, false) + utf8.decode(partB, true), '肌肤✨')

  // Verify token refresh retries with updated Authorization header on 401
  let currentToken = 'stale-token'
  const headersSeen = []
  const refreshedApi = loadChatApi({
    getAccessToken: () => currentToken,
    refreshAccessTokenForRequest: async () => {
      currentToken = 'fresh-token'
      return true
    },
  })
  const streamed = []
  let attempts = 0
  global.wx = {
    request(options) {
      attempts += 1
      headersSeen.push(options.header.Authorization)
      const task = {
        abort() {},
        onChunkReceived(cb) {
          this._onChunk = cb
        },
      }
      queueMicrotask(() => {
        if (attempts === 1) {
          options.success({ statusCode: 401, data: bytes('') })
        } else {
          const payload = bytes(event('chunk', '重连成功') + event('done'))
          task._onChunk({ data: payload })
          options.success({ statusCode: 200, data: payload })
        }
      })
      return task
    },
  }
  await refreshedApi.ChatApi.sendMessageStream(
    { sessionId: 's1', messageType: 'text', content: 'hi', userLocation: null },
    { onData: (c) => streamed.push(c) },
  )
  assert.deepEqual(headersSeen, ['Bearer stale-token', 'Bearer fresh-token'])
  assert.deepEqual(streamed, ['重连成功'])
  delete global.wx
})

test('sse-stream rejects when onChunkReceived delivers non-ArrayBuffer chunk', async () => {
  const api = loadChatApi({ baseUrl: 'http://mock.local', accessToken: 'tok-1' })
  global.wx = {
    request(options) {
      const task = {
        abort() {},
        onChunkReceived(cb) {
          this._cb = cb
        },
      }
      queueMicrotask(() => {
        task._cb({ data: 'not-an-arraybuffer' })
      })
      return task
    },
  }
  try {
    await assert.rejects(
      () => api.ChatApi.sendMessageStream(
        { sessionId: 's1', messageType: 'text', content: 'hi', userLocation: null },
        { onData: () => {} },
      ),
      /SSE 响应分片不是有效的 ArrayBuffer/,
    )
  } finally {
    delete global.wx
  }
})

test('TTFT-LOC: explicit city weather skips location IPC, negative auth is cached, and slow location caps at 250ms', async () => {
  const api = loadChatApi()
  assert.equal(typeof api.hasExplicitWeatherLocation, 'function')
  assert.equal(typeof api.resetCachedUserLocation, 'function')
  assert.equal(api.hasExplicitWeatherLocation('沈阳天气如何'), true)
  assert.equal(api.hasExplicitWeatherLocation('苏州市明天紫外线强吗'), true)
  assert.equal(api.hasExplicitWeatherLocation('今天天气如何'), false)
  assert.equal(api.hasExplicitWeatherLocation('去超市要涂防晒吗'), false)

  let getSettingCalls = 0
  let getLocationCalls = 0
  let requestSentAt = 0
  const raw = event('chunk', '晴') + event('done')

  global.wx = {
    getSetting({ success }) {
      getSettingCalls += 1
      setTimeout(() => success({ authSetting: { 'scope.userLocation': false } }), 80)
    },
    getLocation({ success }) {
      getLocationCalls += 1
      success({ latitude: 41.8, longitude: 123.4 })
    },
    request(options) {
      requestSentAt = Date.now()
      let cb
      queueMicrotask(() => {
        if (cb) cb({ data: bytes(raw) })
        options.success({ statusCode: 200, data: bytes(raw) })
      })
      return {
        abort() {},
        onChunkReceived(fn) {
          cb = fn
        },
      }
    },
  }

  try {
    // 1. Explicit city ("沈阳天气如何") must NOT call getSetting or getLocation at all
    await api.ChatApi.sendMessageStream(
      { sessionId: 's-loc', messageType: 'text', content: '沈阳天气如何' },
      { onData() {}, onDone() {} },
    )
    assert.equal(getSettingCalls, 0)
    assert.equal(getLocationCalls, 0)

    // 2. First generic weather query checks getSetting once (scope=false), caches negative result
    await api.ChatApi.sendMessageStream(
      { sessionId: 's-loc', messageType: 'text', content: '今天天气如何' },
      { onData() {}, onDone() {} },
    )
    assert.equal(getSettingCalls, 1)
    assert.equal(getLocationCalls, 0)

    // 3. Second generic weather query hits negative cache with 0 getSetting IPC calls (<15ms)
    const t0 = Date.now()
    await api.ChatApi.sendMessageStream(
      { sessionId: 's-loc', messageType: 'text', content: '明天天气呢' },
      { onData() {}, onDone() {} },
    )
    assert.equal(getSettingCalls, 1)
    assert.ok(requestSentAt - t0 < 30, `expected <30ms cached dispatch, got ${requestSentAt - t0}ms`)

    // 4. Resetting cache + hanging 800ms getLocation caps wait to <= 320ms instead of 1500ms
    api.resetCachedUserLocation()
    global.wx.getSetting = ({ success }) => {
      success({ authSetting: { 'scope.userLocation': true } })
    }
    global.wx.getLocation = () => {
      getLocationCalls += 1
      // Intentionally never resolves within 800ms
    }
    const tSlow = Date.now()
    await api.ChatApi.sendMessageStream(
      { sessionId: 's-loc', messageType: 'text', content: '今天天气如何' },
      { onData() {}, onDone() {} },
    )
    const waited = requestSentAt - tSlow
    assert.equal(getLocationCalls, 1)
    assert.ok(waited < 350, `expected <=350ms race cap, got ${waited}ms`)
  } finally {
    delete global.wx
  }
})

