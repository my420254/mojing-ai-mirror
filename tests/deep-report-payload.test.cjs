const assert = require('node:assert/strict')
const test = require('node:test')

const {
  normalizeDeepReport,
  hasDeepReportContent,
} = require('../miniprogram/utils/deep-report-payload')

test('深度报告兼容后端返回的 JSON 字符串分区', () => {
  const report = normalizeDeepReport({
    reportId: 'report-1',
    pageData: {
      overview: '{}',
      decode: JSON.stringify({
        signals: [{ name: '泛红' }, { name: '痘痘' }, { name: '屏障' }],
      }),
      secret: JSON.stringify({
        morningSteps: [{ name: '温和清洁' }],
      }),
      track: '{}',
    },
  })

  assert.equal(report.pageData.decode.signals.length, 3)
  assert.equal(report.pageData.decode.signals[0].name, '泛红')
  assert.equal(report.pageData.secret.morningSteps[0].name, '温和清洁')
  assert.equal(hasDeepReportContent(report), true)
})

test('深度报告兼容顶层 snake_case 与双重 JSON 编码', () => {
  const report = normalizeDeepReport({
    decode_json: JSON.stringify(JSON.stringify({
      signals: [{ name: '黑头' }],
    })),
  })

  assert.deepEqual(report.pageData.decode.signals, [{ name: '黑头' }])
})

test('只有追踪元数据时不把报告误判为有展示结果', () => {
  assert.equal(hasDeepReportContent({
    pageData: {
      overview: '{}',
      decode: '{}',
      secret: '{}',
      track: JSON.stringify({ task_id: 'task-1' }),
    },
  }), false)
})

test('deepreport 服务在业务 code !== 0 时显式 reject，防止伪成功提示', async () => {
  const Module = require('node:module')
  const fs = require('node:fs')
  const ts = require('typescript')
  const originalTs = Module._extensions['.ts']
  Module._extensions['.ts'] = function (mod, filename) {
    const out = ts.transpileModule(fs.readFileSync(filename, 'utf8'), {
      compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020, esModuleInterop: true },
      fileName: filename,
    }).outputText
    mod._compile(out, filename)
  }
  const reqPath = require.resolve('../miniprogram/utils/request.ts')
  const origCache = require.cache[reqPath]
  require.cache[reqPath] = {
    id: reqPath,
    filename: reqPath,
    loaded: true,
    exports: {
      __esModule: true,
      default: async () => ({ code: 50, msg: 'REPORT_REGENERATE_FAILED', data: null }),
    },
  }
  const apiPath = require.resolve('../miniprogram/api/deep-report.ts')
  delete require.cache[apiPath]
  try {
    const { DeepReportService } = require(apiPath)
    await assert.rejects(
      () => DeepReportService.getReport('rep-1'),
      (err) => err instanceof Error && err.message.includes('REPORT_REGENERATE_FAILED') && err.code === 50,
    )
    await assert.rejects(
      () => DeepReportService.getReportList(10),
      /REPORT_REGENERATE_FAILED/,
    )
  } finally {
    Module._extensions['.ts'] = originalTs
    delete require.cache[apiPath]
    if (origCache) require.cache[reqPath] = origCache
    else delete require.cache[reqPath]
  }
})
