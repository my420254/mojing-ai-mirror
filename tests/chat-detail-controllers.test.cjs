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

test('generation-progress-controller: active task with progressPercent anchors createdAt and shares chased storage with detail page', async () => {
  const storage = new Map()
  const wx = {
    getStorageSync(key) { return storage.has(key) ? storage.get(key) : '' },
    setStorageSync(key, value) { storage.set(key, value) },
    removeStorageSync(key) { storage.delete(key) },
  }

  const appliedCards = []
  const progressUiCalls = []
  const createdIso = '2026-11-23T06:00:00.000Z'
  const updatedIso = '2026-11-23T06:02:00.000Z'

  const gpCtrl = loadTsModule(
    'miniprogram/pages/chat-detail/controllers/generation-progress-controller.ts',
    {
      globals: { wx },
      mocks: {
        'miniprogram/utils/user-info.ts': { getStoredUserId: () => 'u-1' },
        'miniprogram/utils/request.ts': { getAccessToken: () => 'tok-1' },
        'miniprogram/api/task.ts': {
          __esModule: true,
          default: {
            async get(taskId) {
              return {
                code: 0,
                data: {
                  taskId,
                  taskType: 'deep_report',
                  serviceDomain: 'deep_research',
                  status: 'running',
                  stage: 'image_analysis',
                  progressPercent: 15,
                  createdAt: createdIso,
                  updatedAt: updatedIso,
                  card: {
                    card_kind: 'task',
                    card_id: `task:${taskId}`,
                    source_kind: 'deep_report',
                    title: '深度报告',
                    task: { task_id: taskId, status: 'active', progress_percent: 15 },
                  },
                },
              }
            },
          },
        },
      },
    },
  )

  const displayMod = loadTsModule('miniprogram/utils/generation-progress-display.ts', { globals: { wx } })
  const extMod = loadTsModule('miniprogram/utils/external-task-progress.ts', { globals: { wx } })
  const storageKey = displayMod.getGenerationProgressDisplayStorageKey('deep-report', {
    taskId: 't-sync-15',
    reportId: 't-sync-15',
    resultId: 't-sync-15',
    stageCode: 'overall',
    surface: 'shared',
  })

  // Simulate inside progress page already chasing to 22% within image_analysis stage
  const ceiling = extMod.externalTaskProgressCeiling('deep-report', 'image_analysis', 'running')
  assert.ok(ceiling > 15)
  displayMod.saveDeepReportDisplayProgress(storageKey, 22, ceiling)

  const host = {
    _isUnloading: false,
    _pageVisible: true,
    _generationProgressRequestSeq: 1,
    _generationRestoreTaskIds: new Set(['t-sync-15']),
    _generationProgressDisplayTargets: {},
    _generationProgressAnimateTimer: 0,
    data: {
      pendingImages: [],
      fromHub: true,
      generationProgressCards: [],
    },
    _applyServerFunctionCard(raw, sentAtMs) { appliedCards.push({ raw, sentAtMs }) },
    _visibleProgressCards(cards) { return cards },
    _applyProgressUi(cards, _msgs, extra) { progressUiCalls.push({ cards, extra }) },
    _msgListHeightsDataForInputStrip() { return {} },
    _hubProcessCardCount(cards) { return cards.length },
  }

  await gpCtrl.refreshGenerationProgressTask(host, 't-sync-15')

  assert.equal(appliedCards.length, 1)
  assert.equal(appliedCards[0].sentAtMs, Date.parse(createdIso))
  assert.ok(host._generationProgressDisplayTargets['deep-report'])
  assert.equal(host._generationProgressDisplayTargets['deep-report'].storageKey, storageKey)
  assert.equal(host._generationProgressDisplayTargets['deep-report'].target, ceiling)
  assert.equal(progressUiCalls.length, 1)
  assert.equal(progressUiCalls[0].cards[0].progress, 22)
  assert.equal(displayMod.readDeepReportDisplayProgress(storageKey), 22)
})

test('generation-progress-controller: tapping progress button opens progress page instead of jumping to skin-diary tab', async () => {
  const navigatedUrls = []
  const switchedTabs = []
  const wx = {
    getStorageSync() { return '' },
    setStorageSync() {},
    navigateTo(opts) { navigatedUrls.push(opts.url) },
    switchTab(opts) { switchedTabs.push(opts.url) },
    showToast() {},
    showLoading() {},
    hideLoading() {},
  }

  const gpCtrl = loadTsModule(
    'miniprogram/pages/chat-detail/controllers/generation-progress-controller.ts',
    {
      globals: { wx },
      mocks: {
        'miniprogram/utils/behavior-tracker.ts': {
          setNextPageTrigger() {},
          trackAction() {},
        },
        'miniprogram/utils/request.ts': {
          getAccessToken: () => 'tok-1',
        },
        'miniprogram/api/task.ts': {
          __esModule: true,
          default: {
            async getResult() {
              return { code: 0, data: { taskId: 't-diary-1', contentId: 'd-1' } }
            },
          },
          TaskApi: {
            async getResult() {
              return { code: 0, data: { taskId: 't-diary-1', contentId: 'd-1' } }
            },
          },
        },
        'miniprogram/api/skin-diary.ts': {
          __esModule: true,
          default: {
            async listHistory() {
              return { code: 0, data: { records: [{ id: 'd-1' }] } }
            },
            async getLatest() {
              return { code: 0, data: { id: 'd-1' } }
            },
          },
        },
      },
    },
  )

  const card = {
    kind: 'skin-diary',
    taskId: 't-diary-1',
    reportId: 'd-1',
    status: 'completed',
    label: '已完成',
    interactive: true,
  }

  const makeHost = () => ({
    _generationProgressNavigating: false,
    data: {
      fromHub: true,
      generationProgressCards: [card],
    },
    setData() {},
    _resolveProgressCardFromTap() { return card },
    _rememberHubCardReturn() {},
    _forgetHubTempReturn() {},
    _agentReturnQuery() { return '&from=agent' },
  })

  // 1. Button with data-action="progress" must open generation-progress page, NOT switchTab to skin-diary
  const host1 = makeHost()
  gpCtrl.handleGenerationProgressTap(host1, {
    currentTarget: { dataset: { kind: 'skin-diary', action: 'progress' } },
  })
  assert.equal(navigatedUrls.length, 1)
  assert.match(navigatedUrls[0], /^\/pages\/generation-progress\/index\?kind=skin-diary/)
  assert.equal(switchedTabs.length, 0)

  // 2. Default card tap (no action="progress") on completed skin-diary switches to skin-diary tab
  const host2 = makeHost()
  gpCtrl.handleGenerationProgressTap(host2, {
    currentTarget: { dataset: { kind: 'skin-diary' } },
  })
  await new Promise((r) => setTimeout(r, 20))
  assert.equal(switchedTabs.length, 1)
  assert.equal(switchedTabs[0], '/pages/skin-diary/index')
})
