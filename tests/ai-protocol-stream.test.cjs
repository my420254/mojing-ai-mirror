const assert = require('node:assert/strict')
const fs = require('node:fs')
const test = require('node:test')
const ts = require('typescript')

function loadAiProtocolStream() {
  const filename = require.resolve('../miniprogram/utils/ai-protocol-stream.ts')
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

const { createAiProtocolStream, splitChatHistoryAiToBubbleTexts } = loadAiProtocolStream()

const wait = (milliseconds) => new Promise((resolve) => setTimeout(resolve, milliseconds))

test('live bubble boundary discards the main-agent leading newline', async () => {
  const snapshots = []
  const stream = createAiProtocolStream({
    initialMessages: [
      { role: 'user', msgKey: 'user-1', content: '天气怎么样' },
      { role: 'ai', msgKey: 'ai-1', content: '' },
    ],
    firstAiMsgKey: 'ai-1',
    onChange(messages) {
      snapshots.push(messages.filter((message) => message.role === 'ai').map((message) => message.content))
    },
  })

  stream.feed('好的。')
  await wait(120)
  stream.feed('[BREAK]\n正文')
  await wait(160)
  stream.destroy()

  const secondBubbleContents = snapshots
    .filter((messages) => messages.length === 2)
    .map((messages) => messages[1] || '')
  assert.ok(secondBubbleContents.length > 0)
  assert.equal(secondBubbleContents.some((content) => content.startsWith('\n')), false)
  assert.equal(secondBubbleContents.at(-1), '正文')
})

test('explicit HotGo boundary creates the same two bubbles after history reload', () => {
  assert.deepEqual(
    splitChatHistoryAiToBubbleTexts('好的，我这就为你介绍。[BREAK]\n我是魔镜精灵。', 'text'),
    ['好的，我这就为你介绍。', '我是魔镜精灵。'],
  )
})

test('legacy opener plus main-agent text is split at its first newline', () => {
  assert.deepEqual(
    splitChatHistoryAiToBubbleTexts('你好呀。\n我是魔镜精灵。\n还可以继续聊护肤。', 'text'),
    ['你好呀。', '我是魔镜精灵。\n还可以继续聊护肤。'],
  )
})

test('a long multiline answer without an opener remains one bubble', () => {
  const firstLine = '长'.repeat(81)
  assert.deepEqual(
    splitChatHistoryAiToBubbleTexts(`${firstLine}\n正文`, 'text'),
    [`${firstLine}\n正文`],
  )
})
