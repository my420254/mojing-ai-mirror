const assert = require('node:assert/strict')
const fs = require('node:fs')
const test = require('node:test')
const ts = require('typescript')

function loadTsModule(relativePath, stubs = {}) {
  const filename = require.resolve(relativePath)
  const source = fs.readFileSync(filename, 'utf8')
  const output = ts.transpileModule(source, {
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2020,
    },
  }).outputText
  const mod = { exports: {} }
  const localRequire = (id) => stubs[id] || require(id)
  new Function('require', 'module', 'exports', output)(localRequire, mod, mod.exports)
  return mod.exports
}

test('skin diary history converts HotGo newest-first rows into chronological clean bubbles', () => {
  const protocol = loadTsModule('../miniprogram/utils/ai-protocol-stream.ts')
  const { mapSkinDiaryChatHistory } = loadTsModule(
    '../miniprogram/utils/skin-diary-chat-presentation.ts',
    { './ai-protocol-stream': protocol },
  )

  assert.deepEqual(mapSkinDiaryChatHistory([
    { role: 'assistant', content: '嗯嗯。[BREAK]\n是不是有什么皮肤小烦恼啦？' },
    { role: 'user', content: '宝贝' },
    { role: 'assistant', content: '嗯嗯。[BREAK]\n怎么啦宝贝？' },
    { role: 'user', content: '在吗' },
  ]), [
    { role: 'user', text: '在吗' },
    { role: 'ai', text: '嗯嗯。' },
    { role: 'ai', text: '怎么啦宝贝？' },
    { role: 'user', text: '宝贝' },
    { role: 'ai', text: '嗯嗯。' },
    { role: 'ai', text: '是不是有什么皮肤小烦恼啦？' },
  ])
})

test('skin diary chat entry opens the exact diary record instead of a latest tab guess', () => {
  const protocol = loadTsModule('../miniprogram/utils/ai-protocol-stream.ts')
  const { skinDiaryChatEntryRoute } = loadTsModule(
    '../miniprogram/utils/skin-diary-chat-presentation.ts',
    { './ai-protocol-stream': protocol },
  )

  assert.equal(
    skinDiaryChatEntryRoute('49'),
    '/pages/skin-diary-history-detail/index?historyRecordId=49',
  )
  assert.equal(skinDiaryChatEntryRoute(''), '')
})
