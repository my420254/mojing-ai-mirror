const test = require('node:test')
const assert = require('node:assert/strict')
const { loadTsModule } = require('./_ts-module-loader.cjs')

function createMemoryWx() {
  const store = new Map()
  return {
    getStorageSync(key) {
      return store.has(key) ? store.get(key) : ''
    },
    setStorageSync(key, value) {
      store.set(key, value)
    },
    removeStorageSync(key) {
      store.delete(key)
    },
    showToast() {},
  }
}

function createCardHarness(wx) {
  const controller = loadTsModule(
    'miniprogram/pages/chat-detail/controllers/hub-card-controller.ts',
    {
      mocks: {
        'miniprogram/utils/user-info.ts': {
          getStoredUserId: () => 'u-a',
          getStoredUserInfo: () => null,
        },
        'miniprogram/utils/hub-entry-state.ts': {
          HUB_DAILY_GREETING_MSG_KEY: 'hub-daily-greeting',
          HUB_DAILY_INFO_HINT: '',
          HUB_DAILY_SUGGESTIONS: [],
          buildDailyInfoFromTimeline: () => null,
          hubDailyPreambleFromCopy: () => null,
          readHubViewedTaskIds: () => new Set(),
        },
        'miniprogram/utils/hub-result-cache.ts': {
          writeHubResultCache: () => {},
        },
      },
      globals: { wx },
    },
  )

  const dismissal = loadTsModule('miniprogram/utils/hub-task-dismissal.ts', {
    globals: { wx },
  })

  const host = {
    _historySessionId: 's-1',
    _serverHubCards: [],
    _liveDecisionCardTimes: {},
    _hubDismissedInfoKeys: new Set(),
    _hubFullTimeline: [],
    _hubViewingHistory: false,
    _hubPreambleDismissed: true,
    _hubWindowStartKey: '',
    _hubHistoryStartMs: 0,
    _hubEntryBoundaryMs: 0,
    _hubHistoryTotal: 0,
    _hardwareSegmentsMore: false,
    _hubMirrorHistory: null,
    _photoCompactOverrides: {},
    _generationProgressDisplayTargets: {},
    data: {
      type: 'genie',
      fromHub: true,
      historyPageNo: 1,
      hubEntryState: 'daily',
      hubPreamble: null,
      generationProgressCards: [],
      messages: [],
    },
    setData(patch, cb) {
      Object.assign(this.data, patch)
      if (cb) cb()
    },
    _hubWorkingMessages() { return this.data.messages },
    _setMessages(msgs) { this.data.messages = msgs },
    _applyProgressUi(cards, baseMessages) {
      const patch = controller.buildHubProgressUi(this, cards, baseMessages)
      this.setData(patch)
    },
    _activeHardwareHandoff() { return null },
    _ensureHubDailyGreetingMessage(m) { return m },
    _ensureHubHardwareHandoffMessage(m) { return m },
    _composeHardwareMessages(m) { return m },
    _hardwareHistoryDayMessages() { return [] },
    _hubLayoutFrom() { return {} },
    _scheduleMessageListViewportSync() {},
    startGenerationProgressAnimation() {},
    stopGenerationProgressAnimation() {},
    hideCompletedProgressCardAfterView() {},
    async _runHubTaskAction() {},
    async _persistDismissedTaskCard() {},
  }

  return { controller, dismissal, host }
}

const failedCard = {
  cardKind: 'task',
  sourceKind: 'skin_diary',
  taskId: 'task-fail-1',
  cardId: 'card-fail-1',
  failed: true,
  status: 'failed',
  title: '肌肤日记生成失败',
  fromServer: true,
}

test('dismissing a failed task card filters it from server cache, progress UI, and final publishHubMessages', () => {
  const wx = createMemoryWx()
  const { controller, dismissal, host } = createCardHarness(wx)

  const retained = { role: 'ai', msgKey: 'keep-1', content: '其他对话', sentAtMs: 1_700_000_000_000 }
  host._serverHubCards = [failedCard]
  host.data.messages = [
    { role: 'hub_card', msgKey: 'hub-task-fail-1', hubFunctionCard: failedCard, sentAtMs: 1_700_000_000_100 },
    retained,
  ]

  controller.handleHubFunctionCardSecondary(host, {
    currentTarget: {
      dataset: {
        kind: 'skin_diary',
        msgKey: 'hub-task-fail-1',
        action: 'dismiss',
        taskId: 'task-fail-1',
      },
    },
  })

  assert.equal(dismissal.isDismissedTaskCard('u-a', 's-1', failedCard), true)
  assert.equal(host._serverHubCards.length, 0)

  // Re-remembering the dismissed card must be ignored.
  controller.rememberServerHubCard(host, failedCard)
  assert.equal(host._serverHubCards.length, 0)

  // Final publish entry also strips the dismissed card even if an older snapshot re-injects it.
  controller.publishHubMessages(host, [
    { role: 'hub_card', msgKey: 'old-fail', hubFunctionCard: failedCard, sentAtMs: 1_700_000_000_100 },
    retained,
  ])
  const publishedKeys = host.data.messages.filter((m) => m.role !== 'time').map((m) => m.msgKey)
  assert.deepEqual(publishedKeys, ['keep-1'])
})

test('non-failed running task cards are not dismissed by failed-task dismissal state', () => {
  const wx = createMemoryWx()
  const { controller, host } = createCardHarness(wx)
  const runningCard = { ...failedCard, failed: false, status: 'running' }

  assert.equal(controller.isCardDismissedForHost(host, runningCard), false)
  controller.rememberServerHubCard(host, runningCard)
  assert.equal(host._serverHubCards.length, 1)
})
