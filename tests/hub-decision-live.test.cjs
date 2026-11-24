const test = require('node:test')
const assert = require('node:assert/strict')
const { loadTsModule } = require('./_ts-module-loader.cjs')

test('repeated decision card_id stays pinned after latest reply during typewriter redraw and unpins once completed', () => {
  let now = 1_700_000_050_000
  const controller = loadTsModule(
    'miniprogram/pages/chat-detail/controllers/hub-card-controller.ts',
    {
      mocks: {
        'miniprogram/utils/user-info.ts': { getStoredUserId: () => 'u-1' },
        'miniprogram/utils/hub-task-dismissal.ts': {
          isDismissedTaskCard: () => false,
          dismissTaskCard: () => {},
        },
      },
      globals: {
        Date: Object.assign(function FakeDate(...args) {
          return new Date(...(args.length ? args : [now]))
        }, { now: () => now, parse: Date.parse, UTC: Date.UTC }),
      },
    },
  )

  const host = {
    _historySessionId: 's-1',
    _serverHubCards: [],
    _liveDecisionCardTimes: {},
    _hubDismissedInfoKeys: new Set(),
    _hubFullTimeline: [],
    _hubViewingHistory: false,
    _hubPreambleDismissed: false,
    _hubWindowStartKey: '',
    _hubHistoryStartMs: 0,
    _hubEntryBoundaryMs: 0,
    _hubHistoryTotal: 0,
    _hardwareSegmentsMore: false,
    _hubMirrorHistory: null,
    _photoCompactOverrides: {},
    _generationProgressDisplayTargets: {},
    data: {
      fromHub: false,
      historyPageNo: 1,
      generationProgressCards: [],
      messages: [
        { role: 'user', msgKey: 'u-1', content: '查成分', sentAtMs: 1_700_000_010_000 },
        { role: 'ai', msgKey: 'ai-1', content: '已查到该产品', sentAtMs: 1_700_000_020_000 },
      ],
    },
    setData(patch, cb) {
      Object.assign(this.data, patch)
      if (cb) cb()
    },
    _hubWorkingMessages() { return this.data.messages },
    _setMessages(msgs) { this.data.messages = msgs },
    _applyProgressUi() {},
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
  }

  const rawPending = {
    card_kind: 'decision',
    card_id: 'dup-card-1',
    decision_status: 'pending',
    source_kind: 'skincare_cabinet',
    title: '是否加入护肤柜？',
    options: [
      { option_id: 'yes', label: '加入', text: '加入' },
      { option_id: 'no', label: '暂不加入', text: '暂不加入' },
    ],
  }

  controller.applyServerFunctionCard(host, rawPending)

  const lastMsg = host.data.messages[host.data.messages.length - 1]
  assert.equal(lastMsg.role, 'hub_card')
  assert.equal(lastMsg.hubFunctionCard.cardId, 'dup-card-1')
  assert.equal(lastMsg.sentAtMs, now)

  // Redrawing from an older snapshot keeps the live decision card at the tail.
  const redrawn = controller.withServerHubCards(host, [
    { role: 'user', msgKey: 'u-1', content: '查成分', sentAtMs: 1_700_000_010_000 },
    { role: 'ai', msgKey: 'ai-1', content: '打字中...', sentAtMs: 1_700_000_020_000 },
  ])
  assert.equal(redrawn[redrawn.length - 1].hubFunctionCard.cardId, 'dup-card-1')
  assert.equal(redrawn[redrawn.length - 1].sentAtMs, now)

  // Once completed, the live decision timestamp is cleared.
  now += 5000
  controller.applyServerFunctionCard(host, {
    ...rawPending,
    decision_status: 'done',
    selected_option_id: 'yes',
  })
  assert.equal(Object.keys(host._liveDecisionCardTimes).length, 0)
})
