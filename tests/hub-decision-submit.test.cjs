const test = require('node:test')
const assert = require('node:assert/strict')
const { loadTsModule } = require('./_ts-module-loader.cjs')

function createDecisionHarness(card, sendImpl) {
  const sent = []
  const toasts = []
  const remembered = []
  let setDataCount = 0

  const wx = {
    showToast(opts) {
      toasts.push(opts)
    },
  }

  const controller = loadTsModule(
    'miniprogram/pages/chat-detail/controllers/hub-decision-controller.ts',
    { globals: { wx } },
  )

  const host = {
    _hubDecisionSubmitting: false,
    _liveDecisionCardTimes: { 'hub-card-decision:card-1': 1700000000000 },
    data: {
      messages: card ? [{ msgKey: 'hub-card-decision:card-1', role: 'hub_card', hubFunctionCard: card }] : [],
      genieSending: false,
      genieChatNeedLogin: false,
      pendingImages: [],
    },
    computeInputCanSend(val) {
      return Boolean(String(val || '').trim())
    },
    _hubWorkingMessages() {
      return this.data.messages
    },
    _setMessages(messages) {
      this.data.messages = messages
    },
    _rememberServerHubCard(view) {
      remembered.push(view)
    },
    _scheduleMessageListViewportSync() {},
    dismissFeatureGuide() {},
    setData(patch, cb) {
      setDataCount += 1
      Object.assign(this.data, patch)
      if (cb) cb()
    },
    async sendGenieTextMessage(text, opts) {
      sent.push({ text, opts })
      if (sendImpl) return sendImpl(text, opts)
    },
  }

  return { controller, host, sent, toasts, remembered, getSetDataCount: () => setDataCount }
}

function decisionCard(overrides = {}) {
  return {
    cardKind: 'decision',
    cardId: 'card-1',
    decisionStatus: 'pending',
    sourceKind: 'skincare_cabinet',
    title: '确认入柜',
    options: [
      { optionId: 'opt-confirm', label: '确认入柜', text: '确认把这瓶精华加入护肤柜' },
      { optionId: 'opt-cancel', label: '暂不加入', text: '暂不加入' },
    ],
    ...overrides,
  }
}

test('decision tap carries paired cardId, optionId, and deterministic idempotencyKey and locks re-entry', async () => {
  let releaseSend
  const gate = new Promise((resolve) => { releaseSend = resolve })
  const { controller, host, sent } = createDecisionHarness(decisionCard(), async () => {
    await gate
  })

  const event = {
    currentTarget: {
      dataset: {
        cardId: 'card-1',
        optionId: 'opt-confirm',
        text: '确认把这瓶精华加入护肤柜',
      },
    },
  }

  const first = controller.handleHubDecisionOptionTap(host, event)
  // Re-entrant tap while in flight must be ignored.
  await controller.handleHubDecisionOptionTap(host, event)
  assert.equal(host._hubDecisionSubmitting, true)
  assert.equal(sent.length, 1)
  assert.equal(sent[0].opts.cardId, 'card-1')
  assert.equal(sent[0].opts.optionId, 'opt-confirm')
  assert.ok(sent[0].opts.idempotencyKey && sent[0].opts.idempotencyKey.includes('card-1'))
  assert.ok(sent[0].opts.idempotencyKey.includes('opt-confirm'))

  releaseSend()
  await first
  assert.equal(host._hubDecisionSubmitting, false)
})

test('decision tap with missing or mismatched cardId/optionId rejects with toast instead of degrading to plain text', async () => {
  const { controller, host, sent, toasts } = createDecisionHarness(decisionCard())

  await controller.handleHubDecisionOptionTap(host, {
    currentTarget: { dataset: { cardId: 'card-1', optionId: 'nonexistent', text: '确认入柜' } },
  })
  await controller.handleHubDecisionOptionTap(host, {
    currentTarget: { dataset: { cardId: '', optionId: 'opt-confirm', text: '确认入柜' } },
  })

  assert.equal(sent.length, 0)
  assert.equal(toasts.length, 2)
  assert.match(toasts[0].title, /失效/)
})

test('confirmHubDecisionAfterResponse marks option selected, clears live timestamp, and removes pending card from stream', () => {
  const { controller, host, remembered } = createDecisionHarness(decisionCard())

  controller.confirmHubDecisionAfterResponse(host, 'card-1', 'opt-confirm')

  assert.equal(remembered.length, 1)
  assert.equal(remembered[0].decisionStatus, 'done')
  assert.equal(remembered[0].selectedOptionId, 'opt-confirm')
  assert.equal(host._liveDecisionCardTimes['hub-card-decision:card-1'], undefined)
  assert.equal(host.data.messages.length, 0)
})
