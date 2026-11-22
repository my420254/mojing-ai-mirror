const assert = require('node:assert/strict')
const fs = require('node:fs')
const test = require('node:test')
const ts = require('typescript')

function withMockWx(mockWx, fn) {
  const prevWx = globalThis.wx
  if (mockWx !== undefined) {
    globalThis.wx = mockWx
  } else {
    delete globalThis.wx
  }
  try {
    return fn()
  } finally {
    if (prevWx !== undefined) {
      globalThis.wx = prevWx
    } else {
      delete globalThis.wx
    }
  }
}

function loadApiConfig() {
  const filename = require.resolve('../miniprogram/config/api.ts')
  const source = fs.readFileSync(filename, 'utf8')
  const output = ts.transpileModule(source, {
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2020,
    },
  }).outputText
  const mod = { exports: {} }
  new Function('require', 'module', 'exports', output)(require, mod, mod.exports)
  return mod.exports
}

test('手机预览使用测试 HotGo 且不携带固定验证码', () => {
  withMockWx(
    {
      getSystemInfoSync: () => ({ platform: 'ios' }),
      getStorageSync: () => '',
    },
    () => {
      const config = loadApiConfig()
      const authSource = fs.readFileSync(
        require.resolve('../miniprogram/api/auth.ts'),
        'utf8',
      )

      assert.equal(config.resolveHttpBaseUrl(), 'https://test.onrunlab.com')
      assert.equal(config.DEVICE_REALTIME_WEBSOCKET_URL, 'wss://test.onrunlab.com/connection/websocket')
      assert.equal('ACCEPTANCE_VERIFICATION_CODE' in config, false)
      assert.doesNotMatch(authSource, /ACCEPTANCE_VERIFICATION_CODE/)
      assert.doesNotMatch(authSource, /code:\s*ACCEPTANCE_VERIFICATION_CODE/)
    },
  )
})

test('微信开发者工具默认优先连接本机网关，本地不可达或显式指定时回退云端', () => {
  let override = ''
  withMockWx(
    {
      getSystemInfoSync: () => ({ platform: 'devtools' }),
      getStorageSync: (key) => (key === 'MOJING_API_ENV' ? override : ''),
    },
    () => {
      const devtoolsConfig = loadApiConfig()

      assert.equal(devtoolsConfig.resolveHttpBaseUrl(), 'http://127.0.0.1:8000')
      assert.equal(
        devtoolsConfig.resolveRealtimeWebsocketUrl(),
        'ws://127.0.0.1:8000/connection/websocket',
      )

      devtoolsConfig.setLocalGatewayUnavailableFallback(true)
      assert.equal(devtoolsConfig.resolveHttpBaseUrl(), 'https://test.onrunlab.com')
      assert.equal(
        devtoolsConfig.resolveRealtimeWebsocketUrl(),
        'wss://test.onrunlab.com/connection/websocket',
      )

      devtoolsConfig.setLocalGatewayUnavailableFallback(false)
      override = 'remote'
      assert.equal(devtoolsConfig.resolveHttpBaseUrl(), 'https://test.onrunlab.com')
      override = 'local'
      assert.equal(devtoolsConfig.resolveHttpBaseUrl(), 'http://127.0.0.1:8000')
    },
  )
})

test('优先使用 wx.getDeviceInfo() 识别开发者工具，避免触发 getSystemInfoSync 弃用警告', () => {
  let deprecatedCalled = false
  withMockWx(
    {
      getDeviceInfo: () => ({ platform: 'devtools' }),
      getSystemInfoSync: () => {
        deprecatedCalled = true
        return { platform: 'devtools' }
      },
      getStorageSync: () => '',
    },
    () => {
      const config = loadApiConfig()
      assert.equal(config.isWechatDevtoolsSimulator(), true)
      assert.equal(config.resolveHttpBaseUrl(), 'http://127.0.0.1:8000')
      assert.equal(deprecatedCalled, false)
    },
  )
})
