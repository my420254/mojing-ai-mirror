const test = require('node:test')
const assert = require('node:assert/strict')
const { loadTsModule } = require('./_ts-module-loader.cjs')

test('chat-controller: computeComposerCanSend, stopGenieThinking, and finishCurrentGenieTurn handle state transitions cleanly', async () => {
  const boundaryCalls = []
  const toasts = []
  const wx = {
    showToast(opts) { toasts.push(opts) },
    getStorageSync() { return '' },
    setStorageSync() {},
  }

  const chatCtrl = loadTsModule(
    'miniprogram/pages/chat-detail/controllers/chat-controller.ts',
    {
      mocks: {
        'miniprogram/api/chat.ts': {
          ChatApi: {
            async recordSessionBoundary(sid) {
              boundaryCalls.push(sid)
              return { code: 0 }
            },
          },
        },
        'miniprogram/utils/user-info.ts': {
          getStoredUserId: () => 'u-1',
          getStoredUserInfo: () => null,
          getStoredUserDisplayName: () => '',
          substituteUserPlaceholders: (s) => s,
        },
        'miniprogram/utils/request.ts': {
          getAccessToken: () => 'tok-1',
          isLikelyNetworkFailure: () => false,
        },
      },
      globals: { wx },
    },
  )

  // 1. computeComposerCanSend edge cases
  assert.equal(chatCtrl.computeComposerCanSend({ data: { type: 'genie', genieSending: true, inputValue: 'hi', pendingImages: [] } }), false)
  assert.equal(chatCtrl.computeComposerCanSend({ data: { type: 'genie', genieChatNeedLogin: true, inputValue: 'hi', pendingImages: [] } }), false)
  assert.equal(chatCtrl.computeComposerCanSend({ data: { type: 'genie', inputValue: '   ', pendingImages: [] } }), false)
  assert.equal(chatCtrl.computeComposerCanSend({ data: { type: 'genie', inputValue: '', pendingImages: ['tmp://a.jpg'] } }), true)
  assert.equal(chatCtrl.computeComposerCanSend({ data: { type: 'genie', inputValue: '测肤', pendingImages: [] } }), true)

  // 2. stopGenieThinking aborts SSE, destroys stream, replaces blank AI bubble, flushes sync
  let aborted = false
  let destroyed = false
  let flushed = false
  const host = {
    _isUnloading: false,
    _genieLastSendAt: 0,
    _manualStopSending: false,
    _historySessionId: 'sess-9',
    _hubFullTimeline: [],
    _hubWindowStartKey: '',
    _hubViewingHistory: false,
    _hubHasLeftListTop: false,
    _hubHistoryRevealBlockedUntil: 0,
    _liveDecisionCardTimes: {},
    _activeSseTask: { abort() { aborted = true } },
    _activeAiStream: { destroy() { destroyed = true } },
    data: {
      type: 'genie',
      fromHub: true,
      inputValue: 'hello',
      pendingImages: [],
      genieSending: true,
      messages: [
        { role: 'user', msgKey: 'u-1', content: 'hi' },
        { role: 'ai', msgKey: 'ai-1', content: '   ', thinkingActive: true },
      ],
    },
    setData(patch, cb) {
      Object.assign(this.data, patch)
      if (cb) cb()
    },
    _hubWorkingMessages() { return this.data.messages },
    _publishHubMessages(full, extra) {
      this.data.messages = full
      Object.assign(this.data, extra || {})
    },
    _hubPersistTurns() {},
    _flushRealtimeMessageSync() { flushed = true },
  }

  chatCtrl.stopGenieThinking(host)
  assert.equal(aborted, true)
  assert.equal(destroyed, true)
  assert.equal(flushed, true)
  assert.equal(host.data.genieSending, false)
  assert.equal(host.data.messages[1].content, '已停止思考')
  assert.equal(host.data.messages[1].thinkingActive, false)

  // 3. finishCurrentGenieTurn stales pending decision cards and appends hub_turn boundary
  host.data.messages = [
    {
      role: 'hub_card',
      msgKey: 'card-1',
      hubFunctionCard: { cardKind: 'decision', cardId: 'd-1', decisionStatus: 'pending', options: [] },
    },
    { role: 'ai', msgKey: 'ai-2', content: '请问要入柜吗？' },
  ]
  await chatCtrl.finishCurrentGenieTurn(host)
  assert.deepEqual(boundaryCalls, ['sess-9'])
  assert.equal(host.data.messages[0].hubFunctionCard.decisionStaled, true)
  const last = host.data.messages[host.data.messages.length - 1]
  assert.equal(last.role, 'hub_turn')
  assert.equal(last.content, '先聊到这里')
  assert.equal(last.scrollTargetMsgKey, 'ai-2')
})

test('generation-progress-controller: domain filter, active task ID collection, and subscription teardown', () => {
  const gpCtrl = loadTsModule(
    'miniprogram/pages/chat-detail/controllers/generation-progress-controller.ts',
    {
      mocks: {
        'miniprogram/utils/user-info.ts': { getStoredUserId: () => 'u-1' },
        'miniprogram/utils/request.ts': { getAccessToken: () => 'tok-1' },
      },
    },
  )

  assert.equal(gpCtrl.shouldRefreshGenerationProgress(undefined), true)
  assert.equal(gpCtrl.shouldRefreshGenerationProgress({ serviceDomain: 'deep_research' }), true)
  assert.equal(gpCtrl.shouldRefreshGenerationProgress({ serviceDomain: 'skin_diary' }), true)
  assert.equal(gpCtrl.shouldRefreshGenerationProgress({ serviceDomain: 'skincare_cabinet' }), true)
  assert.equal(gpCtrl.shouldRefreshGenerationProgress({ serviceDomain: 'skinvault' }), true)
  assert.equal(gpCtrl.shouldRefreshGenerationProgress({ serviceDomain: 'unrelated_domain' }), false)

  let unsubscribed = false
  let gateReset = false
  const host = {
    _generationProgressPollTimer: 0,
    _generationProgressAnimateTimer: 0,
    _generationProgressRefreshRetryTimer: 0,
    _cabinetCompletedProgressTimer: 0,
    _generationProgressRequestSeq: 3,
    _generationRestoreTaskIds: new Set(['t-restore']),
    _unsubscribeTaskRealtime: () => { unsubscribed = true },
    _taskSyncGate: { reset() { gateReset = true } },
    data: {
      generationProgressCards: [
        { kind: 'deep-report', taskId: 't-run', status: 'running' },
        { kind: 'skin-diary', taskId: 't-done', status: 'completed' },
        { kind: 'skincare-cabinet', taskId: 't-fail', status: 'failed' },
      ],
    },
    _hubWorkingMessages() {
      return [
        { role: 'hub_card', hubFunctionCard: { cardKind: 'task', failed: false, sourceKind: 'skin-diary', taskId: 't-msg' } },
      ]
    },
  }

  const ids = gpCtrl.collectGenerationTaskIds(host)
  assert.equal(ids.has('t-restore'), true)
  assert.equal(ids.has('t-run'), true)
  assert.equal(ids.has('t-msg'), true)
  assert.equal(ids.has('t-done'), false)
  assert.equal(ids.has('t-fail'), false)

  gpCtrl.stopGenerationProgressSubscription(host)
  assert.equal(unsubscribed, true)
  assert.equal(gateReset, true)
  assert.equal(host._unsubscribeTaskRealtime, null)
  assert.equal(host._generationProgressRequestSeq, 4)
})

test('skin-capture-controller: pending photo state and unauthenticated / in-flight guards', async () => {
  const toasts = []
  let token = ''
  const wx = {
    showToast(opts) { toasts.push(opts) },
  }

  const skinCtrl = loadTsModule(
    'miniprogram/pages/chat-detail/controllers/skin-capture-controller.ts',
    {
      mocks: {
        'miniprogram/utils/request.ts': { getAccessToken: () => token },
        'miniprogram/utils/user-info.ts': { getStoredUserId: () => 'u-1', getStoredUserDisplayName: () => '' },
      },
      globals: { wx },
    },
  )

  const host = {
    data: {
      type: 'genie',
      genieSending: false,
      genieChatNeedLogin: true,
      showAttach: false,
      inputValue: '',
      pendingImages: [],
      pendingPhotoPath: '',
    },
    setData(patch) { Object.assign(this.data, patch) },
    computeInputCanSend(val, pending) {
      return Boolean(String(val || '').trim() || (pending && pending.length > 0))
    },
    _msgListHeightsDataForInputStrip() { return {} },
    collapsePreparation() {},
  }

  skinCtrl.toggleAttachPanel(host)
  assert.equal(host.data.showAttach, false)
  assert.equal(toasts.length, 1)

  host.data.genieChatNeedLogin = false
  skinCtrl.toggleAttachPanel(host)
  assert.equal(host.data.showAttach, true)

  skinCtrl.setPendingPhotoOnHost(host, 'http://tmp/photo1.jpg')
  assert.deepEqual(host.data.pendingImages, ['http://tmp/photo1.jpg'])
  assert.equal(host.data.showAttach, false)
  assert.equal(host.data.inputCanSend, true)

  skinCtrl.removePendingPhotoOnHost(host)
  assert.deepEqual(host.data.pendingImages, [])
  assert.equal(host.data.inputCanSend, false)

  // Missing access token prevents upload/send
  await skinCtrl.applySkinAnalysisFromImage(host, 'http://tmp/photo1.jpg')
  assert.equal(host.data.genieSending, false)
  assert.equal(toasts.length, 2)

  // Active send blocks concurrent image send
  token = 'tok-1'
  host.data.genieSending = true
  await skinCtrl.applySkinAnalysisFromImage(host, 'http://tmp/photo2.jpg')
  assert.equal(toasts.length, 3)
  assert.match(toasts[2].title, /等待上一条/)
})
