const test = require('node:test')
const assert = require('node:assert/strict')
const { loadTsModule } = require('./_ts-module-loader.cjs')

const decisionController = loadTsModule(
  'miniprogram/pages/chat-detail/controllers/hub-decision-controller.ts',
)

function makeDecisionMsg(msgKey, cardId, title, decisionStatus = 'pending') {
  return {
    role: 'hub_card',
    msgKey,
    hubFunctionCard: {
      revision: 1,
      cardKind: 'decision',
      sourceKind: 'skincare_cabinet',
      cardId,
      taskId: '',
      title,
      body: '确认后将从你的护肤柜中移出。',
      options: [
        { optionId: 'confirm_delete', label: '确认移出', actionType: 'select', sendText: '确认移出' },
        { optionId: 'keep', label: '先保留', actionType: 'select', sendText: '先保留' },
      ],
      selectedOptionId: decisionStatus === 'done' ? 'keep' : '',
      decisionStatus,
      failed: false,
      actionPending: false,
      showProgress: false,
      progress: 0,
      primaryAction: { label: '', action: '' },
      secondaryAction: { label: '', action: '' },
    },
  }
}

test('derivePendingDecisionBanner hides when no pending card or card is already at bottom of viewport', () => {
  assert.equal(typeof decisionController.derivePendingDecisionBanner, 'function')

  // Empty timeline
  assert.equal(decisionController.derivePendingDecisionBanner([], []), null)

  // Already resolved decision card -> null
  const doneCard = makeDecisionMsg('m-done', 'skincare_cabinet:delete:1', '确认移出这款护肤品吗？', 'done')
  const tail = [
    doneCard,
    { role: 'user', msgKey: 'u-1', content: '今天天气如何' },
    { role: 'ai', msgKey: 'a-1', content: '今天晴朗' },
    { role: 'user', msgKey: 'u-2', content: '谢谢' },
  ]
  assert.equal(decisionController.derivePendingDecisionBanner(tail, tail), null)

  // Pending card right at bottom (last message or second-to-last followed by 1 AI bubble) -> null
  const pendingAtBottom = [
    { role: 'user', msgKey: 'u-0', content: 'B5面霜用完了' },
    makeDecisionMsg('m-pend', 'skincare_cabinet:delete:2', '确认移出这款护肤品吗？', 'pending'),
    { role: 'ai', msgKey: 'a-0', content: '请点击卡片确认是否移出' },
  ]
  assert.equal(decisionController.derivePendingDecisionBanner(pendingAtBottom, pendingAtBottom), null)
})

test('derivePendingDecisionBanner surfaces sticky pill when buried by >=2 messages or hidden in Hub history', () => {
  const card1 = makeDecisionMsg('m-p1', 'skincare_cabinet:delete:10', '确认移出理肤泉B5吗？', 'pending')
  const card2 = makeDecisionMsg('m-p2', 'skincare_cabinet:replace:20', '确认替换安热沙防晒吗？', 'pending')
  const buriedTimeline = [
    card1,
    card2,
    { role: 'time', msgKey: 't-1', timeLabel: '12:00' },
    { role: 'user', msgKey: 'u-1', content: '今天天气如何' },
    { role: 'ai', msgKey: 'a-1', content: '北京今天晴' },
  ]
  const banner = decisionController.derivePendingDecisionBanner(buriedTimeline, buriedTimeline)
  assert.deepEqual(banner, {
    count: 2,
    cardId: 'skincare_cabinet:replace:20',
    msgKey: 'm-p2',
    title: '确认替换安热沙防晒吗？',
  })

  // Hub reopen case: full working timeline has pending card, but visible current-round slice does not
  const hubVisibleCurrentRound = [
    { role: 'ai', msgKey: 'hub-daily-greeting', content: '早上好' },
  ]
  const hubBanner = decisionController.derivePendingDecisionBanner([card1], hubVisibleCurrentRound)
  assert.deepEqual(hubBanner, {
    count: 1,
    cardId: 'skincare_cabinet:delete:10',
    msgKey: 'm-p1',
    title: '确认移出理肤泉B5吗？',
  })
})

test('locatePendingDecisionCard, dismissPendingDecisionBanner, and confirmHubDecisionAfterResponse manage lifecycle cleanly', async () => {
  const card = makeDecisionMsg('m-p1', 'skincare_cabinet:delete:99', '确认移出这款护肤品吗？', 'pending')
  const allMsgs = [
    card,
    { role: 'user', msgKey: 'u-1', content: '你好' },
    { role: 'ai', msgKey: 'a-1', content: '你好呀' },
  ]
  const patches = []
  let revealedTarget = ''

  const host = {
    _hubDecisionSubmitting: false,
    _dismissedPendingDecisionCardIds: new Set(),
    data: {
      fromHub: false,
      messages: [...allMsgs],
      pendingDecisionBanner: decisionController.derivePendingDecisionBanner(allMsgs, allMsgs),
    },
    computeInputCanSend: () => false,
    _hubWorkingMessages: () => host.data.messages,
    _rememberServerHubCard: () => {},
    _scheduleMessageListViewportSync: () => {},
    sendGenieTextMessage: async () => {},
    dismissFeatureGuide: () => {},
    _revealHubHistoryDay: async (target) => {
      revealedTarget = target
    },
    setData(patch, cb) {
      patches.push(patch)
      Object.assign(host.data, patch)
      if (cb) cb()
    },
    _setMessages(nextMsgs, extra = {}) {
      host.data.messages = nextMsgs
      const nextBanner = decisionController.derivePendingDecisionBanner(
        nextMsgs,
        nextMsgs,
        host._dismissedPendingDecisionCardIds,
      )
      host.setData({ messages: nextMsgs, pendingDecisionBanner: nextBanner, ...extra })
    },
  }

  assert.equal(host.data.pendingDecisionBanner?.cardId, 'skincare_cabinet:delete:99')

  // 1) Locate when visible in data.messages -> sets scrollToId to msg-0
  await decisionController.locatePendingDecisionCard(host)
  assert.equal(host.data.scrollToId, 'msg-0')
  assert.equal(revealedTarget, '')

  // 2) Locate in Hub mode when absent from visible data.messages -> calls _revealHubHistoryDay
  host.data.fromHub = true
  host.data.messages = [{ role: 'ai', msgKey: 'hub-daily-greeting', content: '早安' }]
  host._hubWorkingMessages = () => allMsgs
  await decisionController.locatePendingDecisionCard(host)
  assert.equal(revealedTarget, 'm-p1')

  // 3) Single-session dismiss hides this cardId without deleting the underlying card
  host.data.fromHub = false
  host.data.messages = [...allMsgs]
  host._hubWorkingMessages = () => host.data.messages
  decisionController.dismissPendingDecisionBanner(host)
  assert.equal(host.data.pendingDecisionBanner, null)
  assert.equal(host._dismissedPendingDecisionCardIds.has('skincare_cabinet:delete:99'), true)

  // 4) Confirming decision removes card and clears banner & dismissed entry
  host._dismissedPendingDecisionCardIds.clear()
  host._setMessages([...allMsgs])
  assert.equal(host.data.pendingDecisionBanner?.cardId, 'skincare_cabinet:delete:99')
  decisionController.confirmHubDecisionAfterResponse(host, 'skincare_cabinet:delete:99', 'keep')
  assert.equal(host.data.pendingDecisionBanner, null)
  assert.equal(host.data.messages.some((m) => m.msgKey === 'm-p1'), false)
})
