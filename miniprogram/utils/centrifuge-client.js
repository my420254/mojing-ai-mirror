const centrifugeModule = require('centrifuge')
const { Centrifuge, State } = centrifugeModule
const UnauthorizedError = centrifugeModule.UnauthorizedError || Centrifuge.UnauthorizedError
const { createEventBus } = require('./event-bus')

const NOOP_EVENT_TARGET = {
  addEventListener() {},
  removeEventListener() {},
}

function asRecord(value) {
  return value && typeof value === 'object' && !Array.isArray(value) ? value : {}
}

function stringValue(value) {
  if (value === undefined || value === null) return ''
  return String(value).trim()
}

function unwrapRealtimeTokenPayload(response) {
  const root = asRecord(response)
  const rawCode = root.code
  const code = typeof rawCode === 'number' ? rawCode : Number(rawCode || 0)
  const msg = stringValue(root.msg || root.message)
  const data = asRecord(root.data)
  const result = asRecord(data.result)
  const payload = Object.keys(result).length > 0 ? result : data
  const channels = Array.isArray(payload.channels)
    ? payload.channels.map(stringValue).filter(Boolean)
    : []

  return {
    code,
    msg,
    token: stringValue(payload.token),
    channels,
  }
}

function isNonRetryableTokenError(code, msg) {
  const normalized = stringValue(msg).toLowerCase()
  return (
    code === 50
    || normalized.includes('realtime_token_secret_unresolved')
    || normalized.includes('secret unresolved')
    || normalized.includes('secret is required')
    || normalized.includes('auth_token_required')
  )
}

function inferChannelKind(channel) {
  const parts = stringValue(channel).split(':')
  return parts.length > 0 ? parts[parts.length - 1] : ''
}

function normalizeSocketError(err) {
  if (err instanceof Error) return err
  if (err && typeof err === 'object' && err.errMsg) return new Error(String(err.errMsg))
  return new Error(stringValue(err) || 'WEBSOCKET_ERROR')
}

/**
 * Adapt WeChat Mini Program `wx.connectSocket` (`SocketTask`) into the W3C
 * `WebSocket` constructor contract required by `centrifuge`.
 */
function createWxWebSocketClass(connectSocket, onTransportError) {
  class WxWebSocketAdapter {
    constructor(url) {
      this.url = url
      this.readyState = WxWebSocketAdapter.CONNECTING
      this.onopen = null
      this.onmessage = null
      this.onerror = null
      this.onclose = null

      try {
        this._task = connectSocket({ url })
      } catch (err) {
        const error = normalizeSocketError(err)
        onTransportError(error)
        this.readyState = WxWebSocketAdapter.CLOSED
        queueMicrotask(() => {
          this.onerror?.(error)
          this.onclose?.({ code: 1006, reason: error.message, wasClean: false })
        })
        return
      }

      if (!this._task) {
        const error = new Error('SOCKET_TASK_UNAVAILABLE')
        onTransportError(error)
        this.readyState = WxWebSocketAdapter.CLOSED
        queueMicrotask(() => {
          this.onerror?.(error)
          this.onclose?.({ code: 1006, reason: error.message, wasClean: false })
        })
        return
      }

      this._task.onOpen?.(() => {
        if (this.readyState === WxWebSocketAdapter.CLOSED) return
        this.readyState = WxWebSocketAdapter.OPEN
        this.onopen?.({})
      })

      this._task.onMessage?.((event) => {
        const data = event && Object.prototype.hasOwnProperty.call(event, 'data') ? event.data : event
        this.onmessage?.({ data })
      })

      this._task.onError?.((err) => {
        const error = normalizeSocketError(err)
        onTransportError(error)
        this.onerror?.(error)
        if (this.readyState === WxWebSocketAdapter.CONNECTING) {
          this.readyState = WxWebSocketAdapter.CLOSED
          this.onclose?.({ code: 1006, reason: error.message, wasClean: false })
        }
      })

      this._task.onClose?.((event) => {
        this.readyState = WxWebSocketAdapter.CLOSED
        const info = asRecord(event)
        this.onclose?.({
          code: typeof info.code === 'number' ? info.code : 1000,
          reason: stringValue(info.reason),
          wasClean: true,
        })
      })
    }

    send(data) {
      if (this.readyState !== WxWebSocketAdapter.OPEN) {
        throw new Error('WEBSOCKET_NOT_OPEN')
      }
      this._task.send({ data })
    }

    close(code, reason) {
      if (
        this.readyState === WxWebSocketAdapter.CLOSING
        || this.readyState === WxWebSocketAdapter.CLOSED
      ) {
        return
      }
      this.readyState = WxWebSocketAdapter.CLOSING
      const opts = {}
      if (typeof code === 'number') opts.code = code
      if (typeof reason === 'string' && reason) opts.reason = reason
      try {
        this._task?.close?.(opts)
      } finally {
        this.readyState = WxWebSocketAdapter.CLOSED
      }
    }
  }

  WxWebSocketAdapter.CONNECTING = 0
  WxWebSocketAdapter.OPEN = 1
  WxWebSocketAdapter.CLOSING = 2
  WxWebSocketAdapter.CLOSED = 3
  return WxWebSocketAdapter
}

function createCentrifugeClient(dependencies) {
  const bus = createEventBus()
  const channelByKind = new Map()
  let sdk = null
  let sdkUrl = ''
  let hasConnectedBefore = false
  let pendingConnect = null
  let lastAttemptError = null

  function resolveUrl() {
    const raw = typeof dependencies.websocketUrl === 'function'
      ? dependencies.websocketUrl()
      : dependencies.websocketUrl
    return stringValue(raw)
  }

  function settlePendingSuccess() {
    if (!pendingConnect) return
    const current = pendingConnect
    pendingConnect = null
    lastAttemptError = null
    current.resolve()
  }

  function settlePendingFailure(err) {
    if (!pendingConnect) return
    const current = pendingConnect
    pendingConnect = null
    current.reject(err)
  }

  function recordChannels(channels) {
    channelByKind.clear()
    channels.forEach((channel) => {
      const kind = inferChannelKind(channel)
      if (kind) channelByKind.set(kind, channel)
    })
  }

  function dispatchPublication(channel, data) {
    for (const [kind, mappedChannel] of channelByKind.entries()) {
      if (mappedChannel === channel) {
        bus.emit(`pub:${kind}`, data)
        return
      }
    }
    const inferredKind = inferChannelKind(channel)
    if (inferredKind) {
      bus.emit(`pub:${inferredKind}`, data)
    }
  }

  async function fetchTokenForSdk() {
    const response = await dependencies.getToken()
    const parsed = unwrapRealtimeTokenPayload(response)
    if (parsed.code !== 0 || !parsed.token) {
      const message = parsed.msg || `REALTIME_TOKEN_ERROR_${parsed.code}`
      if (isNonRetryableTokenError(parsed.code, message)) {
        const fatal = new UnauthorizedError(message)
        lastAttemptError = fatal
        throw fatal
      }
      const err = new Error(message)
      lastAttemptError = err
      throw err
    }
    recordChannels(parsed.channels)
    return parsed.token
  }

  function teardownSdk() {
    if (!sdk) return
    const current = sdk
    sdk = null
    sdkUrl = ''
    try {
      current.disconnect()
    } finally {
      current.removeAllListeners()
      // Swallow deferred async error emissions (e.g. in-flight command cancellation) after disconnect.
      current.on('error', () => {})
    }
  }

  function ensureSdk(targetUrl) {
    if (sdk && sdkUrl === targetUrl) return sdk
    teardownSdk()

    const WebSocketImpl = createWxWebSocketClass(dependencies.connectSocket, (err) => {
      lastAttemptError = err
      settlePendingFailure(err)
    })

    sdk = new Centrifuge(targetUrl, {
      websocket: WebSocketImpl,
      name: 'mojing-miniprogram',
      minReconnectDelay: dependencies.minReconnectDelayMs ?? 1000,
      maxReconnectDelay: dependencies.maxReconnectDelayMs ?? 15000,
      timeout: dependencies.timeoutMs ?? 5000,
      networkEventTarget: NOOP_EVENT_TARGET,
      pageEventTarget: NOOP_EVENT_TARGET,
      getToken: fetchTokenForSdk,
    })
    sdkUrl = targetUrl

    sdk.on('connected', () => {
      const reconnected = hasConnectedBefore
      hasConnectedBefore = true
      settlePendingSuccess()
      if (reconnected) {
        bus.emit('sync_required', { reason: 'reconnected' })
      }
    })

    sdk.on('publication', (ctx) => {
      dispatchPublication(ctx.channel, ctx.data)
    })

    sdk.on('error', (ctx) => {
      if (ctx?.error?.message) {
        lastAttemptError = new Error(ctx.error.message)
      }
    })

    sdk.on('disconnected', (ctx) => {
      if (!pendingConnect) return
      const err = lastAttemptError || new Error(stringValue(ctx?.reason) || 'CENTRIFUGE_DISCONNECTED')
      settlePendingFailure(err)
    })

    return sdk
  }

  function connect() {
    if (sdk && sdk.state === State.Connected) {
      return Promise.resolve()
    }
    const targetUrl = resolveUrl()
    if (!targetUrl) {
      return Promise.reject(new Error('REALTIME_WEBSOCKET_URL_REQUIRED'))
    }
    const client = ensureSdk(targetUrl)
    if (pendingConnect) return pendingConnect.promise

    let resolvePending
    let rejectPending
    const promise = new Promise((resolve, reject) => {
      resolvePending = resolve
      rejectPending = reject
    })
    pendingConnect = { resolve: resolvePending, reject: rejectPending, promise }
    lastAttemptError = null
    client.connect()
    return promise
  }

  function disconnect() {
    hasConnectedBefore = false
    settlePendingFailure(new Error('CENTRIFUGE_DISCONNECTED'))
    teardownSdk()
  }

  function subscribe(kind, listener) {
    return bus.on(`pub:${kind}`, listener)
  }

  function onSyncRequired(listener) {
    return bus.on('sync_required', listener)
  }

  return {
    connect,
    disconnect,
    isConnected: () => Boolean(sdk && sdk.state === State.Connected),
    subscribe,
    onSyncRequired,
  }
}

let centrifugeClient = null
if (typeof wx !== 'undefined') {
  const RealtimeApi = require('../api/realtime').default
  const { resolveRealtimeWebsocketUrl } = require('../config/api')
  centrifugeClient = createCentrifugeClient({
    getToken: () => RealtimeApi.getToken(),
    connectSocket: (options) => wx.connectSocket(options),
    websocketUrl: () => resolveRealtimeWebsocketUrl(),
  })
}

module.exports = {
  createCentrifugeClient,
  centrifugeClient,
}
