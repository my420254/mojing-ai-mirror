const test = require('node:test')
const assert = require('node:assert/strict')

const { createCentrifugeClient } = require('../miniprogram/utils/centrifuge-client.js')

function createSocketHarness() {
  const sent = []
  const handlers = {}
  const socket = {
    onOpen(handler) { handlers.open = handler },
    onMessage(handler) { handlers.message = handler },
    onError(handler) { handlers.error = handler },
    onClose(handler) { handlers.close = handler },
    send({ data }) {
      for (const line of String(data).trim().split('\n')) {
        if (line) sent.push(JSON.parse(line))
      }
    },
    close(opts = {}) {
      handlers.close?.({ code: opts.code || 1000, reason: opts.reason || '' })
    },
  }
  return {
    socket,
    sent,
    open() { handlers.open?.() },
    message(packet) { handlers.message?.({ data: JSON.stringify(packet) }) },
    close(info = { code: 1006, reason: 'closed' }) { handlers.close?.(info) },
    error(message = 'network error') { handlers.error?.({ errMsg: message }) },
  }
}

async function waitFor(predicate, timeoutMs = 1500) {
  const deadline = Date.now() + timeoutMs
  while (!predicate()) {
    if (Date.now() > deadline) {
      throw new Error('Timed out waiting for async condition')
    }
    await new Promise((resolve) => setTimeout(resolve, 10))
  }
}

test('one connection receives publications across every server-subscribed user channel', async () => {
  const harness = createSocketHarness()
  let socketCount = 0
  const client = createCentrifugeClient({
    getToken: async () => ({
      code: 0,
      data: {
        token: 'signed-token',
        channels: ['user:user-1:tasks', 'user:user-1:messages'],
      },
    }),
    connectSocket: () => {
      socketCount += 1
      return harness.socket
    },
    websocketUrl: 'wss://realtime.test/connection/websocket',
  })
  const taskEvents = []
  const msgEvents = []
  client.subscribe('tasks', (ev) => taskEvents.push(ev))
  client.subscribe('messages', (ev) => msgEvents.push(ev))

  const connected = client.connect()
  await waitFor(() => socketCount === 1)
  harness.open()
  await waitFor(() => harness.sent.some((cmd) => Boolean(cmd.connect)))
  const connectCmd = harness.sent.find((cmd) => Boolean(cmd.connect))
  harness.message({
    id: connectCmd.id,
    connect: {
      client: 'client-1',
      version: '5.4.9',
      subs: {
        'user:user-1:tasks': {},
        'user:user-1:messages': {},
      },
    },
  })
  await connected

  assert.equal(socketCount, 1)
  assert.equal(client.isConnected(), true)

  harness.message({
    push: {
      channel: 'user:user-1:tasks',
      pub: { data: { event_type: 'task.changed', id: 't1' } },
    },
  })
  harness.message({
    push: {
      channel: 'user:user-1:messages',
      pub: { data: { event_type: 'messages.changed', id: 'm1' } },
    },
  })

  await waitFor(() => taskEvents.length === 1 && msgEvents.length === 1)
  assert.deepEqual(taskEvents, [{ event_type: 'task.changed', id: 't1' }])
  assert.deepEqual(msgEvents, [{ event_type: 'messages.changed', id: 'm1' }])
  client.disconnect()
  assert.equal(client.isConnected(), false)
})

test('the shared connection renews its token in-band before TTL expires', async () => {
  const harness = createSocketHarness()
  let tokenCount = 0
  let socketCount = 0
  const client = createCentrifugeClient({
    getToken: async () => {
      tokenCount += 1
      return {
        code: 0,
        data: {
          token: `signed-token-${tokenCount}`,
          channels: ['user:user-1:tasks'],
        },
      }
    },
    connectSocket: () => {
      socketCount += 1
      return harness.socket
    },
    websocketUrl: 'wss://realtime.test/connection/websocket',
  })

  const connected = client.connect()
  await waitFor(() => socketCount === 1)
  harness.open()
  await waitFor(() => harness.sent.some((cmd) => Boolean(cmd.connect)))
  const connectCmd = harness.sent.find((cmd) => Boolean(cmd.connect))
  assert.deepEqual(connectCmd.connect, {
    token: 'signed-token-1',
    name: 'mojing-miniprogram',
  })
  harness.message({
    id: connectCmd.id,
    connect: {
      client: 'client-1',
      version: '5.4.9',
      expires: true,
      ttl: 1,
      subs: { 'user:user-1:tasks': {} },
    },
  })
  await connected

  await waitFor(() => harness.sent.some((cmd) => Boolean(cmd.refresh)), 2500)
  const refreshCmd = harness.sent.find((cmd) => Boolean(cmd.refresh))
  assert.equal(refreshCmd.refresh.token, 'signed-token-2')
  assert.equal(socketCount, 1)
  client.disconnect()
})

test('an authenticated shared connection reconnects without page listeners and signals sync', async () => {
  const harnesses = [createSocketHarness(), createSocketHarness()]
  let socketCount = 0
  const client = createCentrifugeClient({
    getToken: async () => ({
      code: 0,
      data: { token: 'signed-token', channels: ['user:user-1:notifications'] },
    }),
    connectSocket: () => harnesses[socketCount++].socket,
    websocketUrl: 'wss://realtime.test/connection/websocket',
    minReconnectDelayMs: 15,
    maxReconnectDelayMs: 30,
  })
  const syncSignals = []
  client.onSyncRequired((sig) => syncSignals.push(sig))

  const connected = client.connect()
  await waitFor(() => socketCount === 1)
  harnesses[0].open()
  await waitFor(() => harnesses[0].sent.some((cmd) => Boolean(cmd.connect)))
  harnesses[0].message({
    id: harnesses[0].sent[0].id,
    connect: { client: 'c1', subs: { 'user:user-1:notifications': {} } },
  })
  await connected

  harnesses[0].close({ code: 1006, reason: 'drop' })
  await waitFor(() => socketCount === 2)
  harnesses[1].open()
  await waitFor(() => harnesses[1].sent.some((cmd) => Boolean(cmd.connect)))
  harnesses[1].message({
    id: harnesses[1].sent[0].id,
    connect: { client: 'c2', subs: { 'user:user-1:notifications': {} } },
  })
  await waitFor(() => syncSignals.length === 1)
  assert.deepEqual(syncSignals, [{ reason: 'reconnected' }])
  client.disconnect()
})

test('an initial socket failure rejects connect() and enters the SDK reconnect policy', async () => {
  const harnesses = [createSocketHarness(), createSocketHarness()]
  let socketCount = 0
  const client = createCentrifugeClient({
    getToken: async () => ({
      code: 0,
      data: { token: 'signed-token', channels: ['user:user-1:tasks'] },
    }),
    connectSocket: () => harnesses[socketCount++].socket,
    websocketUrl: 'wss://realtime.test/connection/websocket',
    minReconnectDelayMs: 15,
    maxReconnectDelayMs: 30,
  })

  const connecting = client.connect()
  await waitFor(() => socketCount === 1)
  harnesses[0].error('handshake failed')
  await assert.rejects(connecting, /handshake failed/)

  await waitFor(() => socketCount >= 2)
  client.disconnect()
})

test('REALTIME_TOKEN_SECRET_UNRESOLVED stops endless reconnect timers via UnauthorizedError', async () => {
  let socketCount = 0
  let tokenAttempts = 0
  const client = createCentrifugeClient({
    getToken: async () => {
      tokenAttempts += 1
      return {
        code: 50,
        msg: 'REALTIME_TOKEN_SECRET_UNRESOLVED',
        data: {},
      }
    },
    connectSocket: () => {
      socketCount += 1
      return createSocketHarness().socket
    },
    websocketUrl: 'ws://127.0.0.1:8000/connection/websocket',
    minReconnectDelayMs: 15,
    maxReconnectDelayMs: 30,
  })

  await assert.rejects(client.connect(), /REALTIME_TOKEN_SECRET_UNRESOLVED/)
  await new Promise((resolve) => setTimeout(resolve, 60))
  assert.equal(socketCount, 0)
  assert.equal(tokenAttempts, 1)
})

test('concurrent connect() calls reuse the active pending Promise instead of returning undefined', async () => {
  const harness = createSocketHarness()
  let socketCount = 0
  const client = createCentrifugeClient({
    getToken: async () => ({
      code: 0,
      data: { token: 'signed-token', channels: ['user:user-1:devices'] },
    }),
    connectSocket: () => {
      socketCount += 1
      return harness.socket
    },
    websocketUrl: 'wss://realtime.test/connection/websocket',
  })

  const first = client.connect()
  const second = client.connect()
  assert.ok(first && typeof first.then === 'function')
  assert.equal(second, first)

  await waitFor(() => socketCount === 1)
  harness.open()
  await waitFor(() => harness.sent.some((cmd) => Boolean(cmd.connect)))
  harness.message({
    id: harness.sent[0].id,
    connect: { client: 'c-dup', subs: { 'user:user-1:devices': {} } },
  })
  await Promise.all([first, second])
  assert.equal(client.isConnected(), true)
  client.disconnect()
})
