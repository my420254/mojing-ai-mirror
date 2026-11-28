const test = require('node:test')
const assert = require('node:assert/strict')
const { loadTsModule } = require('./_ts-module-loader.cjs')

const helpers = loadTsModule('miniprogram/pages/chat-detail/session-helpers.ts', {
  mocks: {
    'miniprogram/utils/user-info.ts': { getStoredUserId: () => 'u-1', getStoredUserInfo: () => null },
    'miniprogram/utils/request.ts': { getAccessToken: () => 'tok' },
  },
})

function createRefreshHarness(serverList, currentMessages) {
  const storage = new Map([['mojing-chat-active-session-id:u-1', 'sess-1']])
  const wx = {
    getStorageSync(key) { return storage.has(key) ? storage.get(key) : '' },
    setStorageSync(key, val) { storage.set(key, val) },
  }

  const controller = loadTsModule(
    'miniprogram/pages/chat-detail/controllers/incremental-refresh-controller.ts',
    {
      mocks: {
        'miniprogram/api/chat.ts': {
          ChatApi: {
            async listSessions() {
              return { code: 0, data: { list: [{ sessionId: 'sess-1' }] } }
            },
            async getHistory() {
              return { code: 0, data: { list: serverList, total: serverList.length } }
            },
          },
        },
        'miniprogram/utils/user-info.ts': {
          getStoredUserId: () => 'u-1',
          getStoredUserInfo: () => null,
          getStoredUserDisplayName: () => '',
          substituteUserPlaceholders: (text) => text,
        },
        'miniprogram/utils/request.ts': {
          getAccessToken: () => 'tok-1',
        },
      },
      globals: { wx },
    },
  )

  const host = {
    _isUnloading: false,
    _chatAccountVersion: 1,
    _activeSseTask: null,
    _activeAiStream: null,
    _historyLoadInFlight: false,
    _photoCompactOverrides: {},
    _hubFullTimeline: [...currentMessages],
    data: {
      genieSending: false,
      fromHub: false,
      messages: [...currentMessages],
    },
    _hubWorkingMessages() { return this._hubFullTimeline },
    _withHubResultMessages(msgs) { return msgs },
    _setMessages(msgs) {
      this.data.messages = msgs
    },
  }

  return { controller, host }
}

test('isOptimisticPhotoMatch matches by exact URL, remoteImageUrl, or mediaAssetId and rejects mismatched assets', () => {
  const assetId = 'ba93424c-cf48-41b3-bbba-cc35fbfd5e21'
  const remoteUrl = `http://127.0.0.1:8000/media/assets/${assetId}`

  assert.equal(
    helpers.isOptimisticPhotoMatch(
      { msgKey: 'img-1', role: 'user', imageUrl: 'http://tmp/preview.jpg', remoteImageUrl: remoteUrl },
      { messageId: 'm-1', senderType: 'user', imageUrl: remoteUrl },
    ),
    true,
  )
  assert.equal(
    helpers.isOptimisticPhotoMatch(
      { msgKey: 'img-2', role: 'user', imageUrl: 'http://tmp/preview.jpg', mediaAssetId: assetId },
      { messageId: 'm-2', senderType: 'user', imageUrl: remoteUrl },
    ),
    true,
  )
  assert.equal(
    helpers.isOptimisticPhotoMatch(
      { msgKey: 'img-3', role: 'user', imageUrl: 'http://tmp/preview.jpg', mediaAssetId: 'other-id' },
      { messageId: 'm-3', senderType: 'user', imageUrl: remoteUrl },
    ),
    false,
  )
})

test('runIncrementalRefresh replaces optimistic local preview photo instead of rendering duplicate bubble', async () => {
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

  const { controller, host } = createRefreshHarness(
    [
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
    ],
    [optimisticPhoto],
  )

  await controller.runIncrementalRefresh(host)

  const userPhotos = host.data.messages.filter((m) => m.role === 'user' && m.imageUrl)
  assert.equal(userPhotos.length, 1)
  assert.equal(userPhotos[0].msgKey, 'srv-user-1')
  assert.equal(userPhotos[0].imageUrl, remoteUrl)
  assert.equal(userPhotos[0].photoTaskId, 'task-1')
  assert.equal(userPhotos[0].photoDecisionId, 'dec-1')
  assert.equal(userPhotos[0].remoteImageUrl, remoteUrl)
  assert.equal(userPhotos[0].mediaAssetId, assetId)
})
