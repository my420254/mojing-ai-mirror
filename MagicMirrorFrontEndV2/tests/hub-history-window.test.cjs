const test = require('node:test')
const assert = require('node:assert/strict')
const { loadTsModule } = require('./_ts-module-loader.cjs')

const day = (d) => new Date(2026, 3, d).getTime()

function createHistoryHarness(pages, initialTimeline = []) {
  let pageCalls = 0
  const toasts = []

  const wx = {
    showToast(opts) {
      toasts.push(opts)
    },
    getStorageSync() { return '' },
    setStorageSync() {},
  }

  const historyWindowApi = loadTsModule('miniprogram/utils/hub-history-window.ts')

  const controller = loadTsModule(
    'miniprogram/pages/chat-detail/controllers/hub-history-controller.ts',
    {
      mocks: {
        'miniprogram/api/chat.ts': {
          ChatApi: {
            async getHistory() {
              const next = pages[pageCalls++]
              if (next instanceof Error) throw next
              return next || { code: 0, data: { list: [], total: 0 } }
            },
          },
        },
        'miniprogram/utils/user-info.ts': {
          getStoredUserId: () => 'u-1',
          getStoredUserInfo: () => null,
        },
        'miniprogram/utils/request.ts': {
          isLikelyNetworkFailure: () => false,
          toastNetworkUnavailable: () => {},
        },
      },
      globals: { wx },
    },
  )

  const host = {
    _isUnloading: false,
    _loadingMoreLock: false,
    _allowHistoryPullMore: true,
    _hubHistoryRevealBlockedUntil: 0,
    _hubHistoryGestureReady: true,
    _hubHistoryRequestId: 0,
    _historySessionId: 's-1',
    _hubAppHistoryOldestMs: Infinity,
    _hubHistoryTotal: 0,
    _hubViewingHistory: false,
    _hubHistoryStartMs: 0,
    _hubHistoryEndMs: Infinity,
    _hubFullTimeline: [...initialTimeline],
    _hardwareMsgKeys: new Set(),
    _hardwareSegments: [],
    _hardwareSegmentsMore: false,
    _hubMirrorHistory: null,
    data: {
      type: 'genie',
      fromHub: true,
      historyLoading: false,
      historyPageNo: 1,
      hasMoreHistory: true,
      loadingMoreHistory: false,
      scrollToId: '',
      messages: [...initialTimeline],
    },
    setData(patch, cb) {
      Object.assign(this.data, patch)
      if (cb) cb()
    },
    _hubWorkingMessages() {
      return this._hubFullTimeline
    },
    _hardwareHistoryDayMessages() {
      return []
    },
    _withHubResultMessages(msgs) {
      return msgs
    },
    async _fetchHardwareSegmentsPage() {
      return false
    },
    _publishHubMessages(full, extra, cb) {
      const visible = historyWindowApi.historyWindow(full, this._hubHistoryStartMs)
      this.setData({ messages: visible, ...(extra || {}) }, cb)
    },
    _setMessages(msgs, extra, cb) {
      this.setData({ messages: msgs, ...(extra || {}) }, cb)
    },
    _scheduleMessageListViewportSync() {},
  }

  return { controller, historyWindowApi, host, toasts, getPageCalls: () => pageCalls }
}

test('revealHubHistoryDay expands one calendar day at a time and preserves anchor scroll position', async () => {
  const initial = [
    { msgKey: 'a', role: 'user', content: 'day 12', sentAtMs: day(12) + 3600_000 },
    { msgKey: 'b', role: 'ai', content: 'day 13', sentAtMs: day(13) + 3600_000 },
    { msgKey: 'c', role: 'user', content: 'day 14', sentAtMs: day(14) + 3600_000 },
  ]
  const { controller, host } = createHistoryHarness([], initial)
  host._hubViewingHistory = true
  host._hubHistoryStartMs = day(14)
  host.data.messages = [initial[2]]

  await controller.revealHubHistoryDay(host)
  assert.equal(host._hubHistoryStartMs, day(13))
  assert.deepEqual(host.data.messages.map((x) => x.msgKey), ['b', 'c'])
  assert.equal(host.data.scrollToId, 'msg-1')

  await controller.revealHubHistoryDay(host)
  assert.equal(host._hubHistoryStartMs, day(12))
  assert.deepEqual(host.data.messages.map((x) => x.msgKey), ['a', 'b', 'c'])
  assert.equal(host.data.scrollToId, 'msg-1')
})

test('revealHubHistoryDay fetches next page when app history still has older messages for target day', async () => {
  const todayMsg = { msgKey: 'c', role: 'user', content: 'today', sentAtMs: day(14) + 10_000 }
  const { controller, host, getPageCalls } = createHistoryHarness(
    [
      {
        code: 0,
        data: {
          total: 2,
          list: [
            {
              messageId: 'older-1',
              senderType: 'user',
              messageType: 'text',
              content: 'yesterday',
              sendTime: new Date(day(13) + 5_000).toISOString(),
            },
          ],
        },
      },
    ],
    [todayMsg],
  )
  host._hubHistoryTotal = 80
  host._hubAppHistoryOldestMs = day(14) + 10_000
  host._hubViewingHistory = true
  host._hubHistoryStartMs = day(14)

  await controller.revealHubHistoryDay(host)

  assert.equal(getPageCalls(), 1)
  assert.equal(host.data.historyPageNo, 2)
  assert.equal(host._hubHistoryStartMs, day(13))
  assert.deepEqual(host.data.messages.map((x) => x.msgKey), ['older-1', 'c'])
})

test('failed history page preserves window and cursor, toasts failure, and unlocks retry', async () => {
  const initial = [{ msgKey: 'c', role: 'user', content: 'today', sentAtMs: day(14) + 1000 }]
  const { controller, host, toasts } = createHistoryHarness([new Error('offline')], initial)
  host._hubHistoryTotal = 80
  host._hubAppHistoryOldestMs = day(14) + 1000
  const before = host.data.messages

  await controller.revealHubHistoryDay(host)

  assert.equal(host.data.messages, before)
  assert.equal(host.data.historyPageNo, 1)
  assert.equal(host._loadingMoreLock, false)
  assert.equal(host.data.loadingMoreHistory, false)
  assert.equal(toasts.length, 1)
  assert.match(toasts[0].title, /失败/)
})
