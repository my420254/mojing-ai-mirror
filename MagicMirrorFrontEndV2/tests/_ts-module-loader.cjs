const fs = require('node:fs')
const path = require('node:path')
const vm = require('node:vm')
const ts = require('typescript')

const ROOT = path.resolve(__dirname, '..')

function resolveModuleFile(baseDir, spec) {
  const raw = path.resolve(baseDir, spec)
  const candidates = [
    raw,
    `${raw}.ts`,
    `${raw}.js`,
    path.join(raw, 'index.ts'),
    path.join(raw, 'index.js'),
  ]
  for (const candidate of candidates) {
    if (fs.existsSync(candidate) && fs.statSync(candidate).isFile()) {
      return candidate
    }
  }
  throw new Error(`Cannot resolve module "${spec}" from "${baseDir}"`)
}

/**
 * Loads a TypeScript or CommonJS module under the miniprogram tree into the
 * current V8 realm (preserving Array/Object prototypes for assert.deepEqual)
 * while isolating module state, relative require(), and injected globals.
 */
function loadTsModule(relPath, options = {}) {
  const mocks = options.mocks || {}
  const globals = options.globals || {}
  const globalNames = Object.keys(globals)
  const globalValues = globalNames.map((k) => globals[k])
  const cache = new Map()

  function loadFile(absPath) {
    if (cache.has(absPath)) return cache.get(absPath).exports
    const relKey = path.relative(ROOT, absPath).replace(/\\/g, '/')
    if (Object.prototype.hasOwnProperty.call(mocks, relKey)) {
      return mocks[relKey]
    }
    const source = fs.readFileSync(absPath, 'utf8')
    const code = absPath.endsWith('.ts')
      ? ts.transpileModule(source, {
          compilerOptions: {
            module: ts.ModuleKind.CommonJS,
            target: ts.ScriptTarget.ES2020,
            esModuleInterop: true,
          },
          fileName: absPath,
        }).outputText
      : source

    const mod = { exports: {} }
    cache.set(absPath, mod)
    const dir = path.dirname(absPath)

    const localRequire = (spec) => {
      if (Object.prototype.hasOwnProperty.call(mocks, spec)) {
        return mocks[spec]
      }
      if (!spec.startsWith('.')) {
        return require(spec)
      }
      const resolved = resolveModuleFile(dir, spec)
      return loadFile(resolved)
    }

    const argNames = ['exports', 'require', 'module', '__filename', '__dirname', ...globalNames]
    const wrapper = `(function(${argNames.join(', ')}) {\n${code}\n})`
    const fn = vm.runInThisContext(wrapper, { filename: absPath })
    fn(mod.exports, localRequire, mod, absPath, dir, ...globalValues)
    return mod.exports
  }

  return loadFile(path.resolve(ROOT, relPath))
}

module.exports = { loadTsModule }
