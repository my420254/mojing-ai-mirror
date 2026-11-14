const assert = require('node:assert/strict')
const fs = require('node:fs')
const test = require('node:test')
const ts = require('typescript')

const compile = (source) => ts.transpileModule(source, {
  compilerOptions: { target: ts.ScriptTarget.ES2020, module: ts.ModuleKind.CommonJS },
}).outputText

function loadHelpers() {
  const file = require.resolve('../miniprogram/pages/chat-detail/session-helpers.ts')
  const ast = ts.createSourceFile(file, fs.readFileSync(file, 'utf8'), ts.ScriptTarget.Latest, true)
  const fnNames = new Set(['extractMediaAssetIdFromUrl', 'isOptimisticPhotoMatch'])
  const decls = []
  function visit(node) {
    if (ts.isFunctionDeclaration(node) && node.name && fnNames.has(node.name.getText(ast))) {
      decls.push(node.getText(ast).replace(/^export\s+/, ''))
    }
    ts.forEachChild(node, visit)
  }
  visit(ast)
  const mod = { exports: {} }
  new Function('exports', compile(`${decls.join('\n')}\nexports.extractMediaAssetIdFromUrl = extractMediaAssetIdFromUrl\nexports.isOptimisticPhotoMatch = isOptimisticPhotoMatch`))(mod.exports)
  return mod.exports
}

function createRefreshHarness(histList, initialMessages) {
  const helpersFile = require.resolve('../miniprogram/pages/chat-detail/session-helpers.ts')
  const helpersAst = ts.createSourceFile(helpersFile, fs.readFileSync(helpersFile, 'utf8'), ts.ScriptTarget.Latest, true)
  const fnNames = new Set(['extractMediaAssetIdFromUrl', 'isOptimisticPhotoMatch'])
  const decls = []
  function visitHelpers(node) {
    if (ts.isFunctionDeclaration(node) && node.name && fnNames.has(node.name.getText(helpersAst))) {
      decls.push(node.getText(helpersAst).replace(/^export\s+/, ''))
    }
    ts.forEachChild(node, visitHelpers)
  }
  visitHelpers(helpersAst)

  const file = require.resolve('../miniprogram/pages/chat-detail/session-page.ts')
  const ast = ts.createSourceFile(file, fs.readFileSync(file, 'utf8'), ts.ScriptTarget.Latest, true)
  let refreshMethod = ''
  function visit(node) {
    if (ts.isMethodDeclaration(node) && node.name.getText(ast) === 'refreshMessagesIncremental') {
      refreshMethod = node.getText(ast)
    }
    ts.forEachChild(node, visit)
  }
  visit(ast)

  const messageKeyBase = (k) => String(k || '').split('#')[0]
  const parseSendTimeMs = (v) => (v ? Date.parse(v) : 0)
  const normalizeMessageTextForDedupe = (s) => String(s || '').trim()
  const isTempUserMessageKey = (k) => String(k || '').startsWith('u-') || String(k || '').startsWith('img-')
  const isTempAiMessageKey = (k) => String(k || '').startsWith('ai-')
  const isSseTempAiMessageKey = (k) => String(k || '').startsWith('sse-')
  const splitChatHistoryAiToBubbleTexts = (c) => (c ? [c] : [])
  const stripTimeMessages = (rows) => rows.slice()
  const sortConversationByTime = (rows) => rows.slice().sort((a, b) => (a.sentAtMs || 0) - (b.sentAtMs || 0))
  const applyFirstAiWelcomeNickname = (rows) => rows
  const withTimeDividers = (rows) => rows
  const enrichAiBubbleFlags = (rows) => rows
  const mapHistoryVosToMessages = (rows) => rows.map((vo) => ({
    msgKey: String(vo.messageId || ''),
    role: vo.senderType === 'user' ? 'user' : 'ai',
    content: vo.content || '',
    imageUrl: vo.imageUrl || '',
    sentAtMs: parseSendTimeMs(vo.sendTime),
  }))

  const ChatApi = {
    async getHistory() {
      return { code: 0, data: { list: histList, total: histList.length } }
    },
    async listSessions() {
      return { code: 0, data: { list: [] } }
    },
  }

  const page = new Function(
    'getAccessToken',
    'getStoredUserId',
    'wx',
    'accountStorageKey',
    'MOJING_CHAT_SESSION_STORAGE_KEY',
    'ChatApi',
    'stripTimeMessages',
    'messageKeyBase',
    'isTempUserMessageKey',
    'isTempAiMessageKey',
    'isSseTempAiMessageKey',
    'normalizeMessageTextForDedupe',
    'parseSendTimeMs',
    'mapHistoryVosToMessages',
    'splitChatHistoryAiToBubbleTexts',
    'sortConversationByTime',
    'applyFirstAiWelcomeNickname',
    'withTimeDividers',
    'enrichAiBubbleFlags',
    compile(`${decls.join('\n')}\nconst page = {${refreshMethod}}; return page`),
  )(
    () => 'token-1',
    () => 101,
    { getStorageSync: () => 'chat_session_1', setStorageSync() {} },
    (k) => k,
    'mojing_chat_session',
    ChatApi,
    stripTimeMessages,
    messageKeyBase,
    isTempUserMessageKey,
    isTempAiMessageKey,
    isSseTempAiMessageKey,
    normalizeMessageTextForDedupe,
    parseSendTimeMs,
    mapHistoryVosToMessages,
    splitChatHistoryAiToBubbleTexts,
    sortConversationByTime,
    applyFirstAiWelcomeNickname,
    withTimeDividers,
    enrichAiBubbleFlags,
  )

  Object.assign(page, {
    _chatAccountVersion: 1,
    _isUnloading: false,
    _photoCompactOverrides: {},
    data: { type: 'genie', fromHub: true, messages: initialMessages.slice() },
    _hubWorkingMessages() { return this.data.messages },
    _withHubResultMessages(rows) { return rows },
    _setMessages(next) { this.data.messages = next },
  })
  return page
}

test('isOptimisticPhotoMatch matches local preview via remoteImageUrl or mediaAssetId', () => {
  const { extractMediaAssetIdFromUrl, isOptimisticPhotoMatch } = loadHelpers()
  const assetId = 'ba93424c-cf48-41b3-bbba-cc35fbfd5e21'
  const remoteUrl = `http://127.0.0.1:8000/media/assets/${assetId}`

  assert.equal(extractMediaAssetIdFromUrl(remoteUrl), assetId)
  assert.equal(isOptimisticPhotoMatch(
    { msgKey: 'img-1', role: 'user', imageUrl: 'http://tmp/preview.jpg', remoteImageUrl: remoteUrl },
    { messageId: 'm-1', senderType: 'user', imageUrl: remoteUrl },
  ), true)
  assert.equal(isOptimisticPhotoMatch(
    { msgKey: 'img-2', role: 'user', imageUrl: 'wxfile://tmp_abc.jpg', mediaAssetId: assetId },
    { messageId: 'm-2', senderType: 'user', imageUrl: `https://cdn.example.com/media/assets/${assetId}?sig=1` },
  ), true)
  assert.equal(isOptimisticPhotoMatch(
    { msgKey: 'img-3', role: 'user', imageUrl: 'http://tmp/preview.jpg', mediaAssetId: 'other-id' },
    { messageId: 'm-3', senderType: 'user', imageUrl: remoteUrl },
  ), false)
})

test('refreshMessagesIncremental replaces optimistic local preview photo instead of rendering duplicate bubble', async () => {
  const assetId = 'ba93424c-cf48-41b3-bbba-cc35fbfd5e21'
  const remoteUrl = `http://127.0.0.1:8000/media/assets/${assetId}`
  const sentIso = '2026-11-14T03:37:00.000Z'
  const sentMs = Date.parse(sentIso)

  const optimisticPhoto = {
    msgKey: 'img-1794627444942',
    role: 'user',
    imageUrl: 'http://tmp/local-face.jpg',
    remoteImageUrl: remoteUrl,
    mediaAssetId: assetId,
    photoTaskId: 'task-1',
    photoDecisionId: 'dec-1',
    sentAtMs: sentMs - 500,
  }

  const page = createRefreshHarness([
    {
      messageId: 'srv-ai-1',
      senderType: 'ai',
      messageType: 'text',
      content: '宝，这张图只拍到了半张脸哦',
      sendTime: '2026-11-14T03:37:05.000Z',
    },
    {
      messageId: 'srv-user-1',
      senderType: 'user',
      messageType: 'image',
      imageUrl: remoteUrl,
      sendTime: sentIso,
    },
  ], [optimisticPhoto])

  await page.refreshMessagesIncremental()

  const userPhotos = page.data.messages.filter((m) => m.role === 'user' && m.imageUrl)
  assert.equal(userPhotos.length, 1)
  assert.equal(userPhotos[0].msgKey, 'srv-user-1')
  assert.equal(userPhotos[0].imageUrl, remoteUrl)
  assert.equal(userPhotos[0].photoTaskId, 'task-1')
  assert.equal(userPhotos[0].photoDecisionId, 'dec-1')
  assert.equal(userPhotos[0].remoteImageUrl, remoteUrl)
  assert.equal(userPhotos[0].mediaAssetId, assetId)
})
