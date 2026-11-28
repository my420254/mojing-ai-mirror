const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const test = require('node:test')
const vm = require('node:vm')
const ts = require('typescript')

function loadControllerWithMocks({
  skinCalls,
  productCalls,
  getUserId,
  token = 'tok_123',
}) {
  const storage = new Map()
  const moduleCache = new Map()

  const wxMock = {
    getStorageSync(key) {
      return storage.has(key) ? storage.get(key) : ''
    },
    setStorageSync(key, val) {
      storage.set(key, val)
    },
    navigateTo() {},
  }

  function resolveFile(fromDir, spec) {
    const base = path.resolve(fromDir, spec)
    const candidates = [base, `${base}.ts`, `${base}.js`]
    return candidates.find((p) => fs.existsSync(p) && fs.statSync(p).isFile())
  }

  function loadTs(filePath) {
    if (moduleCache.has(filePath)) return moduleCache.get(filePath).exports
    if (filePath.endsWith(path.join('api', 'task.ts'))) {
      const stub = {
        __esModule: true,
        default: {
          async hasCompletedSkinAnalysis() {
            skinCalls.count++
            await new Promise((r) => setTimeout(r, 15))
            return { code: 0, msg: 'ok', data: false }
          },
        },
      }
      moduleCache.set(filePath, { exports: stub })
      return stub
    }
    if (filePath.endsWith(path.join('api', 'skincare-cabinet.ts'))) {
      const stub = {
        SkincareCabinetApi: {
          async listProducts() {
            productCalls.count++
            await new Promise((r) => setTimeout(r, 15))
            return { code: 0, msg: 'ok', data: { list: [] } }
          },
        },
      }
      moduleCache.set(filePath, { exports: stub })
      return stub
    }
    if (filePath.endsWith(path.join('utils', 'request.ts'))) {
      const stub = { getAccessToken: () => token }
      moduleCache.set(filePath, { exports: stub })
      return stub
    }
    if (filePath.endsWith(path.join('utils', 'user-info.ts'))) {
      const stub = { getStoredUserId: () => getUserId() }
      moduleCache.set(filePath, { exports: stub })
      return stub
    }

    const mod = { exports: {} }
    moduleCache.set(filePath, mod)
    const code = ts.transpileModule(fs.readFileSync(filePath, 'utf8'), {
      compilerOptions: {
        module: ts.ModuleKind.CommonJS,
        target: ts.ScriptTarget.ES2020,
        esModuleInterop: true,
      },
      fileName: filePath,
    }).outputText

    const dir = path.dirname(filePath)
    const localRequire = (spec) => {
      if (spec.startsWith('.')) {
        const target = resolveFile(dir, spec)
        if (!target) throw new Error(`Missing ${spec} from ${filePath}`)
        return loadTs(target)
      }
      return require(spec)
    }

    const fn = new vm.Script(`(function(exports,require,module){${code}\n})`, {
      filename: filePath,
    }).runInContext(
      vm.createContext({
        wx: wxMock,
        console,
        Promise,
        setTimeout,
        clearTimeout,
      }),
    )
    fn(mod.exports, localRequire, mod)
    return mod.exports
  }

  return loadTs(
    path.resolve(
      __dirname,
      '../miniprogram/pages/chat-detail/controllers/hub-preparation-controller.ts',
    ),
  )
}

test('Concurrent refreshHubPreparation bursts coalesce onto a single backend request pair per account', async () => {
  const skinCalls = { count: 0 }
  const productCalls = { count: 0 }
  let currentUser = 1001
  const { refreshHubPreparation } = loadControllerWithMocks({
    skinCalls,
    productCalls,
    getUserId: () => currentUser,
  })

  const patches = []
  const host = {
    data: { fromHub: true, preparation: null },
    _isUnloading: false,
    _preparationRequest: 0,
    _preparationAccount: '',
    _preparationInFlightPromise: null,
    _preparationInFlightAccount: '',
    setData(patch) {
      patches.push(patch)
      Object.assign(this.data, patch)
    },
    _hubWorkingMessages: () => [],
    _readGenieCachedMessages: () => undefined,
    async applySkinAnalysisFromImage() {},
  }

  await Promise.all([
    refreshHubPreparation(host),
    refreshHubPreparation(host),
    refreshHubPreparation(host),
    refreshHubPreparation(host),
  ])

  assert.equal(skinCalls.count, 1)
  assert.equal(productCalls.count, 1)
  assert.equal(host._preparationInFlightPromise, null)
  assert.ok(host.data.preparation)
  assert.equal(host.data.preparation.count, 0)

  // Account switch triggers a fresh check rather than reusing previous account's in-flight state
  currentUser = 2002
  await refreshHubPreparation(host)
  assert.equal(skinCalls.count, 2)
  assert.equal(productCalls.count, 2)
})
