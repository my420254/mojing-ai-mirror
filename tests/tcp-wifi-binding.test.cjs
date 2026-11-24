const assert = require('node:assert/strict')
const fs = require('node:fs')
const Module = require('node:module')
const path = require('node:path')
const test = require('node:test')
const ts = require('typescript')

const root = path.resolve(__dirname, '..')
const originalTsLoader = Module._extensions['.ts']

Module._extensions['.ts'] = function compileTypeScript(module, filename) {
  const source = fs.readFileSync(filename, 'utf8')
  const output = ts.transpileModule(source, {
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2020,
      esModuleInterop: true,
    },
    fileName: filename,
  }).outputText
  module._compile(output, filename)
}

test.after(() => {
  Module._extensions['.ts'] = originalTsLoader
})

function loadTcpClient(wxMock) {
  global.wx = wxMock
  const modulePath = path.join(root, 'miniprogram/utils/tcp-client.ts')
  delete require.cache[require.resolve(modulePath)]
  return require(modulePath).default
}

function createSocket(events) {
  let connectHandler = () => {}
  let bindHandler = () => {}

  return {
    onConnect(handler) {
      connectHandler = handler
    },
    onBindWifi(handler) {
      bindHandler = handler
    },
    onMessage() {},
    onError() {},
    onClose() {},
    bindWifi({ BSSID }) {
      events.push(`bind:${BSSID}`)
      setImmediate(() => {
        events.push('bind-success')
        bindHandler()
      })
    },
    connect({ address, port }) {
      events.push(`connect:${address}:${port}`)
      setImmediate(connectHandler)
    },
    close() {},
    write() {},
  }
}

test('Android 必须先把 TCP Socket 绑定到当前魔镜 WiFi，再连接设备地址', async () => {
  const events = []
  const socket = createSocket(events)
  const client = loadTcpClient({
    getSystemInfoSync: () => ({ platform: 'android' }),
    getConnectedWifi: ({ success }) => success({
      wifi: {
        SSID: 'MoJing_68B9D3C42D99_AP',
        BSSID: 'AA:BB:CC:DD:EE:FF',
      },
    }),
    createTCPSocket: () => socket,
  })

  await client.connect('192.168.10.1', 9999)

  assert.deepEqual(events, [
    'bind:AA:BB:CC:DD:EE:FF',
    'bind-success',
    'connect:192.168.10.1:9999',
  ])
})

test('Android 无法取得当前 WiFi BSSID 时不得直接连接错误路由', async () => {
  const events = []
  const socket = createSocket(events)
  const client = loadTcpClient({
    getSystemInfoSync: () => ({ platform: 'android' }),
    getConnectedWifi: ({ fail }) => fail({ errMsg: 'getConnectedWifi:fail' }),
    createTCPSocket: () => socket,
  })

  await assert.rejects(
    client.connect('192.168.10.1', 9999),
    /无法获取当前魔镜 WiFi 信息/,
  )
  assert.deepEqual(events, [])
})

test('Android 绑定魔镜 WiFi 失败时不得继续发起 TCP 连接', async () => {
  const events = []
  let errorHandler = () => {}
  const socket = {
    onConnect() {},
    onBindWifi() {},
    onMessage() {},
    onError(handler) {
      errorHandler = handler
    },
    onClose() {},
    bindWifi({ BSSID }) {
      events.push(`bind:${BSSID}`)
      setImmediate(() => errorHandler({ errMsg: 'bindWifi:fail invalid BSSID' }))
    },
    connect({ address, port }) {
      events.push(`connect:${address}:${port}`)
    },
    close() {},
    write() {},
  }
  const client = loadTcpClient({
    getSystemInfoSync: () => ({ platform: 'android' }),
    getConnectedWifi: ({ success }) => success({
      wifi: {
        SSID: 'MoJing_68B9D3C42D99_AP',
        BSSID: 'AA:BB:CC:DD:EE:FF',
      },
    }),
    createTCPSocket: () => socket,
  })

  await assert.rejects(
    client.connect('192.168.10.1', 9999),
    /bindWifi:fail invalid BSSID/,
  )
  assert.deepEqual(events, ['bind:AA:BB:CC:DD:EE:FF'])
})

test('非 Android 环境保持直接连接 TCP', async () => {
  const events = []
  const socket = createSocket(events)
  const client = loadTcpClient({
    getSystemInfoSync: () => ({ platform: 'ios' }),
    createTCPSocket: () => socket,
  })

  await client.connect('192.168.10.1', 9999)

  assert.deepEqual(events, ['connect:192.168.10.1:9999'])
})

test('setWifi 对外发日志中的 psk 与 pairing_token 深度脱敏，断连时立即 reject 挂起指令', async () => {
  let closeHandler = () => {}
  const loggedLines = []
  const origLog = console.log
  console.log = (...args) => loggedLines.push(args.map(String).join(' '))

  try {
    let connectHandler = () => {}
    let messageHandler = () => {}
    const written = []
    const socket = {
      onConnect(cb) { connectHandler = cb },
      onBindWifi() {},
      onMessage(cb) { messageHandler = cb },
      onError() {},
      onClose(cb) { closeHandler = cb },
      bindWifi() {},
      connect() { setImmediate(connectHandler) },
      close() {},
      write(buf) {
        written.push(Buffer.from(buf).toString('utf8'))
      },
    }
    const client = loadTcpClient({
      getSystemInfoSync: () => ({ platform: 'ios' }),
      createTCPSocket: () => socket,
    })

    await client.connect('192.168.10.1', 9999)

    // 发送带敏感密码和令牌的配网指令，并由断连触发快速失败
    const setWifiPromise = client.setWifi('HomeWiFi', 'SuperSecretPsk123', 'ps-1', 'secret-token-xyz')
    await new Promise((r) => setImmediate(r))

    assert.equal(written.length, 1)
    assert.match(written[0], /SuperSecretPsk123/)
    assert.match(written[0], /secret-token-xyz/)
    const payloadLog = loggedLines.find((line) => line.includes('发送指令: set_wifi')) || ''
    assert.ok(payloadLog.length > 0, 'expected sendCommand log line')
    assert.ok(!payloadLog.includes('SuperSecretPsk123'), 'plaintext WiFi password leaked into logs')
    assert.ok(!payloadLog.includes('secret-token-xyz'), 'plaintext pairing_token leaked into logs')
    assert.match(payloadLog, /\*\*\*REDACTED\*\*\*/)

    // 截断的不完整多字节 UTF-8 尾部不应抛出 RangeError 或产生 NaN
    messageHandler({ message: new Uint8Array([0x7b, 0xE4, 0xB8]).buffer })

    closeHandler()
    await assert.rejects(setWifiPromise, /TCP 连接已关闭/)
  } finally {
    console.log = origLog
  }
})
