import DeepReportApi, { type DeepReportProgressRespVO } from '../../../api/deep-report'
import SkinAnalysisApi from '../../../api/skin-analysis'
import SkinDiaryApi, {
  toHistoryListItem,
  type HistoryListItem,
  type SkinDiaryProgressRespVO,
  type SkinDiaryRespVO,
} from '../../../api/skin-diary'
import {
  SKINCARE_CABINET_FOCUS_RETURN_ROUTE_STORAGE_KEY,
  SKINCARE_PRODUCT_LIST_FOCUS_ID_STORAGE_KEY,
  SkincareCabinetApi,
} from '../../../api/skincare-cabinet'
import TaskApi from '../../../api/task'
import { setNextPageTrigger, trackAction } from '../../../utils/behavior-tracker'
import { createDeferredTaskSync, type DeferredTaskSync } from '../../../utils/deferred-task-sync'
import { externalTaskProgressChaseStep, externalTaskProgressTarget } from '../../../utils/external-task-progress'
import {
  resolveDeepReportDetailId,
  resolveSkinDiaryDetailIds,
  skincareCabinetCompletedPromptRemainingMs,
  uniqueDetailIds,
} from '../../../utils/generation-progress-card'
import {
  GENERATION_PROGRESS_DISPLAY_STAGE_CODE,
  GENERATION_PROGRESS_DISPLAY_SURFACE,
  getGenerationProgressDisplayStorageKey,
  readDeepReportDisplayProgress,
  saveDeepReportDisplayProgress,
} from '../../../utils/generation-progress-display'
import {
  hasViewedCompletedProgress,
  markCompletedProgressViewed,
} from '../../../utils/generation-progress-viewed'
import { markHubTaskViewed } from '../../../utils/hub-entry-state'
import {
  hubProcessTaskId,
  hubResultMessageKey,
  hubResultViewKeys,
  mapServerFunctionCard,
  type HubFunctionCardView,
} from '../../../utils/hub-function-card'
import { getAccessToken } from '../../../utils/request'
import {
  setPendingSkinDiaryOpenRecordId,
  takePendingSkinDiaryOpenRecordId,
} from '../../../utils/skin-diary-history-selection'
import {
  taskRealtimeManager,
  type TaskChangedEvent,
  type TaskSyncSignal,
} from '../../../utils/task-realtime-manager'
import { getStoredUserId } from '../../../utils/user-info'
import {
  GENERATION_DISPLAY_CHASE_INTERVAL_MS,
  GENERATION_DISPLAY_CHASE_STEP,
  GENERATION_DISPLAY_INITIAL_PROGRESS,
  buildCompletedSkinProgressFromLatest,
  buildGenerationProgressCards,
  completedGenerationProgressViewKeys,
  dismissedFailureProgress,
  filterViewedCompletedProgressCards,
  generationAnimationCeiling,
  generationDisplayStartPercent,
  generationTargetPercentForProgress,
  hasAuthoritativeProgressPercent,
  isGenerationProgressCompleted,
  isGenerationProgressFailed,
  normalizePercent,
  parseSendTimeMs,
  type ChatMessage,
  type GenerationProgressCard,
  type GenerationProgressDisplayTarget,
  type GenerationProgressKind,
} from '../session-helpers'

export interface GenerationProgressHost {
  _isUnloading: boolean
  _pageVisible: boolean
  _activeSseTask: unknown
  _activeAiStream: unknown
  _historyLoadInFlight: unknown
  _generationProgressPollTimer: number
  _generationProgressPollBusy: boolean
  _generationProgressAnimateTimer: number
  _generationProgressRefreshRetryTimer: number
  _generationProgressRequestSeq: number
  _generationProgressNavigating?: boolean
  _generationProgressDisplayTargets: Record<string, GenerationProgressDisplayTarget>
  _generationRestoreTaskIds: Set<string>
  _cabinetCompletedProgressTimer: number
  _unsubscribeTaskRealtime: (() => void) | null
  _taskSyncGate: DeferredTaskSync | null
  _serverHubCards: HubFunctionCardView[]
  _hubFullTimeline: ChatMessage[]
  _skinAnalysisOpeningTaskIds: Set<string>
  data: {
    type?: string
    fromHub?: boolean
    genieSending?: boolean
    genieChatNeedLogin?: boolean
    pendingImages: string[]
    messages: ChatMessage[]
    generationProgressCards?: GenerationProgressCard[]
    hubFunctionCards?: HubFunctionCardView[]
  }
  setData: (patch: Record<string, unknown>, cb?: () => void) => void
  refreshPreparation: () => Promise<void> | void
  _hubWorkingMessages: () => ChatMessage[]
  _setMessages: (messages: ChatMessage[], extra?: Record<string, unknown>, cb?: () => void) => void
  _rememberServerHubCard: (view: HubFunctionCardView) => void
  _applyServerFunctionCard: (raw: unknown, occurredAtMs?: number) => void
  _visibleProgressCards: (cards: GenerationProgressCard[]) => GenerationProgressCard[]
  _applyProgressUi: (
    cards: GenerationProgressCard[],
    baseMessages?: ChatMessage[],
    extra?: Record<string, unknown>,
    cb?: () => void,
  ) => void
  _msgListHeightsDataForInputStrip: (
    hasStrip: boolean,
    includeProgressStrip?: boolean,
    hubProcessCardCount?: number,
  ) => Record<string, unknown>
  _hubProcessCardCount: (cards: GenerationProgressCard[]) => number
  _scheduleMessageListViewportSync: (delayMs?: number) => void
  _rememberHubCardReturn: (card?: GenerationProgressCard) => void
  _forgetHubTempReturn: () => void
  _agentReturnQuery: () => string
  _resolveProgressCardFromTap: (e: WechatMiniprogram.TouchEvent) => GenerationProgressCard | undefined
}

export function shouldRefreshGenerationProgress(event: TaskChangedEvent | undefined): boolean {
  if (!event || !event.serviceDomain) return true
  return (
    event.serviceDomain === 'deep_research'
    || event.serviceDomain === 'skin_diary'
    || event.serviceDomain === 'skincare_cabinet'
    || event.serviceDomain === 'skinvault'
  )
}

export function clearCabinetCompletedProgressTimer(host: GenerationProgressHost): void {
  if (!host._cabinetCompletedProgressTimer) return
  clearTimeout(host._cabinetCompletedProgressTimer)
  host._cabinetCompletedProgressTimer = 0
}

export function stopGenerationProgressAnimation(host: GenerationProgressHost): void {
  if (host._generationProgressAnimateTimer) {
    clearInterval(host._generationProgressAnimateTimer)
    host._generationProgressAnimateTimer = 0
  }
}

export function stopGenerationProgressSubscription(host: GenerationProgressHost): void {
  if (host._generationProgressPollTimer) {
    clearInterval(host._generationProgressPollTimer)
    host._generationProgressPollTimer = 0
  }
  if (host._unsubscribeTaskRealtime) {
    host._unsubscribeTaskRealtime()
    host._unsubscribeTaskRealtime = null
  }
  stopGenerationProgressAnimation(host)
  if (host._generationProgressRefreshRetryTimer) {
    clearTimeout(host._generationProgressRefreshRetryTimer)
    host._generationProgressRefreshRetryTimer = 0
  }
  clearCabinetCompletedProgressTimer(host)
  host._taskSyncGate?.reset()
  host._generationProgressRequestSeq += 1
}

export function ensureTaskSyncGate(host: GenerationProgressHost): DeferredTaskSync {
  if (!host._taskSyncGate) {
    host._taskSyncGate = createDeferredTaskSync({
      isBlocked: () => Boolean(
        host.data.genieSending || host._activeSseTask || host._activeAiStream || host._historyLoadInFlight,
      ),
      refresh: async (request) => {
        if (host._isUnloading || !host._pageVisible || host.data.type !== 'genie') return
        if (request.fullSync || !request.taskIds.length) {
          await refreshGenerationProgressCards(host)
          return
        }
        await Promise.all(request.taskIds.map((taskId) => refreshGenerationProgressTask(host, taskId)))
      },
    })
  }
  return host._taskSyncGate
}

export function requestGenerationProgressSync(host: GenerationProgressHost, taskId?: string): void {
  if (taskId) {
    void refreshGenerationProgressTask(host, taskId).catch((error: unknown) => {
      console.warn('[chat-detail][generation-progress] task sync failed', error)
    })
    return
  }
  void ensureTaskSyncGate(host).request(taskId).catch((error: unknown) => {
    console.warn('[chat-detail][generation-progress] deferred task sync failed', error)
  })
}

export function flushGenerationProgressSync(host: GenerationProgressHost): void {
  if (!host._taskSyncGate) return
  void host._taskSyncGate.flush().catch((error: unknown) => {
    console.warn('[chat-detail][generation-progress] deferred task sync failed', error)
  })
}

export function scheduleGenerationProgressRefreshRetry(host: GenerationProgressHost): void {
  if (host._generationProgressRefreshRetryTimer) {
    clearTimeout(host._generationProgressRefreshRetryTimer)
  }
  host._generationProgressRefreshRetryTimer = setTimeout(() => {
    host._generationProgressRefreshRetryTimer = 0
    if (host._isUnloading || host.data.type !== 'genie' || host.data.genieChatNeedLogin) return
    requestGenerationProgressSync(host)
  }, 1200) as unknown as number
}

export function startGenerationProgressSubscription(host: GenerationProgressHost): void {
  if (host.data.type !== 'genie' || host.data.genieChatNeedLogin || !getAccessToken()) return
  if (!host._generationProgressPollTimer) {
    host._generationProgressPollTimer = setInterval(() => {
      void pollActiveGenerationTasks(host)
    }, 8000) as unknown as number
  }
  requestGenerationProgressSync(host)
  if (!host._unsubscribeTaskRealtime) {
    host._unsubscribeTaskRealtime = taskRealtimeManager.onSyncRequired((signal: TaskSyncSignal) => {
      if (!host._pageVisible || host.data.type !== 'genie') return
      if (signal.reason === 'disconnected') {
        requestGenerationProgressSync(host)
      } else if (
        signal.reason === 'reconnected'
        || (signal.reason === 'task.changed' && shouldRefreshGenerationProgress(signal.event))
      ) {
        requestGenerationProgressSync(
          host,
          signal.reason === 'task.changed' ? signal.event?.taskId : undefined,
        )
      }
    })
  }
  void taskRealtimeManager.connect().catch((err: unknown) => {
    console.warn('[chat-detail][generation-progress] connect task realtime failed', err)
    scheduleGenerationProgressRefreshRetry(host)
  })
}

export function startGenerationProgressAnimation(host: GenerationProgressHost): void {
  if (host._generationProgressAnimateTimer) return
  host._generationProgressAnimateTimer = setInterval(() => {
    const cards = host.data.generationProgressCards || []
    let hasActiveTarget = false
    const updates: Record<string, number | string> = {}
    cards.forEach((card, idx) => {
      const target = host._generationProgressDisplayTargets[card.kind]
      if (!target || !target.storageKey || card.status === 'completed' || card.status === 'failed') return
      const current = normalizePercent(card.progress)
      if (current >= target.target) return
      const step = card.kind === 'skin-diary'
        ? externalTaskProgressChaseStep(current, target.target)
        : GENERATION_DISPLAY_CHASE_STEP
      hasActiveTarget = true
      if (step <= 0) return
      const nextProgress = saveDeepReportDisplayProgress(
        target.storageKey,
        Math.min(target.target, current + step),
        target.target,
      )
      updates[`generationProgressCards[${idx}].progress`] = nextProgress
      updates[`generationProgressCards[${idx}].label`] = `${card.title} · ${nextProgress}%`
    })
    if (!hasActiveTarget) {
      stopGenerationProgressAnimation(host)
      return
    }
    if (!Object.keys(updates).length) return
    const nextCards = cards.map((card, idx) => {
      const progress = updates[`generationProgressCards[${idx}].progress`]
      if (typeof progress !== 'number') return card
      return {
        ...card,
        progress,
        label: String(updates[`generationProgressCards[${idx}].label`] || card.label),
      }
    })
    if (host.data.fromHub) {
      host._applyProgressUi(nextCards, undefined, updates, () => {
        host._scheduleMessageListViewportSync(0)
      })
    } else {
      host.setData({ ...updates, hubFunctionCards: host.data.hubFunctionCards }, () => {
        host._scheduleMessageListViewportSync(0)
      })
    }
  }, GENERATION_DISPLAY_CHASE_INTERVAL_MS) as unknown as number
}

export function collectGenerationTaskIds(
  host: GenerationProgressHost,
  messages?: ChatMessage[],
): Set<string> {
  const ids = new Set(host._generationRestoreTaskIds)
  for (const card of host.data.generationProgressCards || []) {
    if (card.taskId && !['completed', 'failed', 'cancelled'].includes(card.status || '')) ids.add(card.taskId)
  }
  for (const message of messages || host._hubWorkingMessages()) {
    const card = message.hubFunctionCard
    if (
      card?.cardKind === 'task'
      && !card.failed
      && ['deep-report', 'skin-diary', 'skincare-cabinet'].includes(card.sourceKind)
    ) {
      const id = hubProcessTaskId(card)
      if (id) ids.add(id)
    }
  }
  return ids
}

export async function restoreGenerationTaskCards(
  host: GenerationProgressHost,
  taskIds: Set<string>,
  snapshots: Array<{
    taskId?: string
    card?: Record<string, unknown>
    createdAt?: string
    updatedAt?: string
    status?: string
  }>,
): Promise<void> {
  const accountId = getStoredUserId()
  const seq = host._generationProgressRequestSeq
  const byId = new Map(snapshots.filter((task) => task.taskId).map((task) => [task.taskId!, task]))
  const ids = new Set([...taskIds, ...byId.keys()])
  const outcomes = await Promise.allSettled(Array.from(ids, async (id) => {
    const snapshot = byId.get(id)
    const view = mapServerFunctionCard(snapshot?.card)
    const task = view?.taskId === id
      ? snapshot
      : await TaskApi.get(id, { showLoading: false, showError: false }).then((res) => (res.code === 0 ? res.data : null))
    return { id, task }
  }))
  if (host._isUnloading || accountId !== getStoredUserId() || seq !== host._generationProgressRequestSeq) return
  for (const outcome of outcomes) {
    if (outcome.status !== 'fulfilled') continue
    const { id, task } = outcome.value
    if (!task || task.taskId !== id) continue
    if (dismissedFailureProgress(task)) {
      host._generationRestoreTaskIds.delete(id)
      continue
    }
    const view = mapServerFunctionCard(task.card)
    if (!view || view.taskId !== id) continue
    const taskTimestamp = view.cardKind === 'result'
      ? (task.updatedAt || task.createdAt)
      : (task.createdAt || task.updatedAt)
    host._rememberServerHubCard({
      ...view,
      occurredAtMs: parseSendTimeMs(taskTimestamp) || view.occurredAtMs,
    })
    if (view.cardKind === 'result' || ['failed', 'cancelled'].includes(task.status || '')) {
      host._generationRestoreTaskIds.delete(id)
    } else {
      host._generationRestoreTaskIds.add(id)
    }
  }
}

export async function pollActiveGenerationTasks(host: GenerationProgressHost): Promise<void> {
  if (
    host._generationProgressPollBusy
    || !host._pageVisible
    || host._isUnloading
    || host.data.type !== 'genie'
    || host.data.genieChatNeedLogin
    || !getAccessToken()
  ) return
  const ids = collectGenerationTaskIds(host)
  if (!ids.size) return
  host._generationProgressPollBusy = true
  try {
    await Promise.allSettled(Array.from(ids, (id) => refreshGenerationProgressTask(host, id)))
  } finally {
    host._generationProgressPollBusy = false
  }
}

export function hideCompletedProgressCardAfterView(
  host: GenerationProgressHost,
  card?: GenerationProgressCard,
): void {
  const viewKeys = completedGenerationProgressViewKeys(card)
  markCompletedProgressViewed(viewKeys)
  const currentCards = host.data.generationProgressCards || []
  const cards = card?.kind === 'skincare-cabinet'
    ? currentCards.filter((item) => (
      item.kind !== 'skincare-cabinet'
      || (Boolean(card.taskId) && item.taskId !== card.taskId)
    ))
    : filterViewedCompletedProgressCards(currentCards)
  clearCabinetCompletedProgressTimer(host)
  host._applyProgressUi(
    cards,
    undefined,
    host._msgListHeightsDataForInputStrip(
      host.data.pendingImages.length > 0,
      cards.length > 0,
      host.data.fromHub ? host._hubProcessCardCount(cards) : 0,
    ),
  )
}

export function scheduleCabinetCompletedProgressDismiss(host: GenerationProgressHost): void {
  clearCabinetCompletedProgressTimer(host)
  const card = (host.data.generationProgressCards || [])
    .find((item) => item.kind === 'skincare-cabinet' && item.status === 'completed')
  if (!card) return
  const remainingMs = skincareCabinetCompletedPromptRemainingMs(card.updatedAt)
  if (remainingMs <= 0) {
    hideCompletedProgressCardAfterView(host, card)
    return
  }
  const taskId = card.taskId
  host._cabinetCompletedProgressTimer = setTimeout(() => {
    host._cabinetCompletedProgressTimer = 0
    const currentCard = (host.data.generationProgressCards || [])
      .find((item) => item.kind === 'skincare-cabinet' && item.status === 'completed')
    if (!currentCard || currentCard.taskId !== taskId) return
    hideCompletedProgressCardAfterView(host, currentCard)
  }, remainingMs) as unknown as number
}

export async function refreshGenerationProgressTask(
  host: GenerationProgressHost,
  taskId: string,
): Promise<void> {
  const accountId = getStoredUserId()
  const requestSeq = host._generationProgressRequestSeq
  const response = await TaskApi.get(taskId, { showLoading: false, showError: false })
  if (
    host._isUnloading
    || !host._pageVisible
    || accountId !== getStoredUserId()
    || requestSeq !== host._generationProgressRequestSeq
  ) return
  const task = response.code === 0 ? response.data : null
  if (!task) return
  if (dismissedFailureProgress(task)) {
    host._serverHubCards = (host._serverHubCards || []).filter((card) => card.taskId !== task.taskId)
    host._applyProgressUi(
      (host.data.generationProgressCards || []).filter((item) => item.taskId !== task.taskId),
      host._hubWorkingMessages().filter((message) => message.hubFunctionCard?.taskId !== task.taskId),
    )
    return
  }

  const authoritativeCard = mapServerFunctionCard(task.card)
  if (authoritativeCard && authoritativeCard.taskId === task.taskId) {
    const taskTimestamp = authoritativeCard.cardKind === 'result'
      ? (task.updatedAt || task.createdAt)
      : (task.createdAt || task.updatedAt)
    host._applyServerFunctionCard(task.card, parseSendTimeMs(taskTimestamp) || 0)
    if (authoritativeCard.cardKind === 'result' || ['failed', 'cancelled'].includes(task.status)) {
      host._generationRestoreTaskIds.delete(taskId)
    }
  }

  const kind: GenerationProgressKind | '' = task.taskType === 'skin_diary' || task.taskType === 'skin_diary_generation'
    ? 'skin-diary'
    : task.taskType === 'skincare_cabinet' || task.taskType === 'cabinet_product_research'
      ? 'skincare-cabinet'
      : task.taskType === 'deep_report' || task.taskType === 'deep_research'
        ? 'deep-report'
        : ''
  if (!kind) return

  const existingCard = (host.data.generationProgressCards || []).find((item) => item.kind === kind)
  const incomingTime = Date.parse(task.updatedAt || task.createdAt || '')
  const existingTime = Date.parse(existingCard?.updatedAt || '')
  if (
    existingCard?.taskId !== task.taskId
    && Number.isFinite(incomingTime)
    && Number.isFinite(existingTime)
    && incomingTime < existingTime
  ) return

  const completed = isGenerationProgressCompleted(task.status)
  const failed = isGenerationProgressFailed(task.status)
  const rawTarget = hasAuthoritativeProgressPercent({
    progressPercent: task.progressPercent,
    status: task.status,
  })
    ? normalizePercent(task.progressPercent)
    : externalTaskProgressTarget(kind, task.stage, task.status)
  const target = generationAnimationCeiling(kind, task.stage, task.status, rawTarget, completed)
  const storageKey = kind !== 'skincare-cabinet' && !completed && !failed
    ? getGenerationProgressDisplayStorageKey(kind, {
      taskId: task.taskId,
      reportId: kind === 'deep-report' ? task.taskId : undefined,
      resultId: task.renderViewId || task.contentId,
      stageCode: GENERATION_PROGRESS_DISPLAY_STAGE_CODE,
      surface: GENERATION_PROGRESS_DISPLAY_SURFACE,
    })
    : ''
  const storedProgress = readDeepReportDisplayProgress(storageKey)
  const currentProgress = existingCard?.taskId === task.taskId
    ? normalizePercent(existingCard.progress)
    : 0
  const displayProgress = completed
    ? 100
    : failed
      ? rawTarget
      : storageKey
        ? saveDeepReportDisplayProgress(
          storageKey,
          Math.max(rawTarget, generationDisplayStartPercent(Math.max(currentProgress, storedProgress), target)),
          target,
        )
        : rawTarget

  const deepProgress: DeepReportProgressRespVO | null = kind === 'deep-report' ? {
    progressPercent: task.progressPercent,
    taskId: task.taskId,
    taskType: task.taskType,
    status: task.status,
    stageCode: task.stage,
    stageName: task.stageLabel,
    reportId: task.taskId,
    resultId: task.renderViewId || task.taskId,
    title: task.title,
    statusLabel: task.statusLabel,
    currentTitle: task.stageLabel || task.message,
    createdAt: task.createdAt,
    updatedAt: task.updatedAt,
  } : null
  const skinProgress: SkinDiaryProgressRespVO | null = kind === 'skin-diary' ? {
    progressPercent: task.progressPercent,
    taskId: task.taskId,
    taskType: task.taskType,
    status: task.status,
    stageCode: task.stage,
    stageName: task.stageLabel,
    resultId: task.renderViewId || task.contentId,
    contentId: task.contentId,
    renderViewId: task.renderViewId,
    title: task.title,
    statusLabel: task.statusLabel,
    currentTitle: task.stageLabel || task.message,
    createdAt: task.createdAt,
    updatedAt: task.updatedAt,
  } : null
  const incomingCards = buildGenerationProgressCards(
    deepProgress,
    kind === 'deep-report' ? displayProgress : undefined,
    skinProgress,
    kind === 'skin-diary' ? displayProgress : undefined,
    kind === 'skincare-cabinet' ? task : null,
  )
  const incomingCard = incomingCards.find((item) => item.kind === kind)
  const cards = host._visibleProgressCards([
    ...(host.data.generationProgressCards || []).filter((item) => item.kind !== kind),
    ...(incomingCard ? [incomingCard] : []),
  ])

  const displayTargets = { ...host._generationProgressDisplayTargets }
  if (!completed && !failed && storageKey && incomingCard) {
    displayTargets[kind] = { storageKey, target }
  } else {
    delete displayTargets[kind]
  }
  host._generationProgressDisplayTargets = displayTargets
  host._applyProgressUi(
    cards,
    undefined,
    host._msgListHeightsDataForInputStrip(
      host.data.pendingImages.length > 0,
      cards.length > 0,
      host.data.fromHub ? host._hubProcessCardCount(cards) : 0,
    ),
    () => {
      host._scheduleMessageListViewportSync(0)
    },
  )
  scheduleCabinetCompletedProgressDismiss(host)
  if (Object.keys(displayTargets).length) startGenerationProgressAnimation(host)
  else stopGenerationProgressAnimation(host)
}

export async function refreshGenerationProgressCards(host: GenerationProgressHost): Promise<void> {
  void host.refreshPreparation()
  if (host.data.type !== 'genie' || host.data.genieChatNeedLogin || !getAccessToken()) return
  if (host.data.genieSending || host._activeSseTask || host._activeAiStream || host._historyLoadInFlight) {
    requestGenerationProgressSync(host)
    return
  }
  const accountId = getStoredUserId()
  const seq = ++host._generationProgressRequestSeq
  try {
    const currentCards = host.data.generationProgressCards || []
    const originalTaskIds = collectGenerationTaskIds(host)
    host._generationRestoreTaskIds = originalTaskIds
    const currentDeepCard = currentCards.find((item) => item.kind === 'deep-report')
    const [deepResult, skinResult, cabinetResult, cabinetAgentResult] = await Promise.all([
      DeepReportApi.getProgress({ showLoading: false, showError: false })
        .then((res) => ({ ok: true as const, res }))
        .catch((err) => ({ ok: false as const, err })),
      SkinDiaryApi.getProgress({ showLoading: false, showError: false })
        .then((res) => ({ ok: true as const, res }))
        .catch((err) => ({ ok: false as const, err })),
      TaskApi.getLatestForType('skincare_cabinet')
        .then((res) => ({ ok: true as const, res }))
        .catch((err) => ({ ok: false as const, err })),
      TaskApi.getLatestForType('cabinet_product_research')
        .then((res) => ({ ok: true as const, res }))
        .catch((err) => ({ ok: false as const, err })),
    ])
    if (seq !== host._generationProgressRequestSeq || accountId !== getStoredUserId()) return
    if (host.data.type !== 'genie' || host.data.genieChatNeedLogin || !getAccessToken()) return
    if (!deepResult.ok) {
      console.warn('[chat-detail][generation-progress] refresh deep report failed', deepResult.err)
    }
    if (!skinResult.ok) {
      console.warn('[chat-detail][generation-progress] refresh skin diary failed', skinResult.err)
    }
    if (!cabinetResult.ok) {
      console.warn('[chat-detail][generation-progress] refresh skincare cabinet failed', cabinetResult.err)
    }
    if (!cabinetAgentResult.ok) {
      console.warn('[chat-detail][generation-progress] refresh agent cabinet research failed', cabinetAgentResult.err)
    }
    const deepProgress = deepResult.ok && deepResult.res.code === 0 ? deepResult.res.data : null
    const skinProgress = skinResult.ok && skinResult.res.code === 0 ? skinResult.res.data : null
    const cabinetCandidates = [
      cabinetResult.ok && cabinetResult.res.code === 0 ? cabinetResult.res.data : null,
      cabinetAgentResult.ok && cabinetAgentResult.res.code === 0 ? cabinetAgentResult.res.data : null,
    ].filter((task): task is NonNullable<typeof task> => Boolean(task))
    const chatTaskIds = new Set(host._hubWorkingMessages().flatMap((message) => [
      message.hubResultCard?.taskId || '',
      message.hubFunctionCard ? hubProcessTaskId(message.hubFunctionCard) : '',
    ]).filter(Boolean))
    const cabinetTask = cabinetCandidates.find((task) => originalTaskIds.has(task.taskId) || chatTaskIds.has(task.taskId))
      || cabinetCandidates.sort((left, right) => (
        (Date.parse(right.updatedAt || right.createdAt || '') || 0)
        - (Date.parse(left.updatedAt || left.createdAt || '') || 0)
      ))[0]
      || null
    await restoreGenerationTaskCards(
      host,
      originalTaskIds,
      [deepProgress, skinProgress, ...cabinetCandidates].filter((task): task is NonNullable<typeof task> => Boolean(task)),
    )
    if (seq !== host._generationProgressRequestSeq || accountId !== getStoredUserId()) return
    let skinLatest: SkinDiaryRespVO | null = null
    let skinLatestFailed = false
    const skinStillRunning = Boolean(
      skinProgress
      && !isGenerationProgressCompleted(skinProgress.status)
      && !isGenerationProgressFailed(skinProgress.status),
    )
    if (!skinProgress || skinStillRunning) {
      try {
        const skinLatestResp = await SkinDiaryApi.getLatest({ showLoading: false, showError: false })
        if (seq !== host._generationProgressRequestSeq || accountId !== getStoredUserId()) return
        if (host.data.type !== 'genie' || host.data.genieChatNeedLogin || !getAccessToken()) return
        skinLatest = skinLatestResp.code === 0 ? skinLatestResp.data : null
      } catch (err) {
        skinLatestFailed = true
        console.warn('[chat-detail][generation-progress] refresh skin diary latest failed', err)
      }
    }
    if (seq !== host._generationProgressRequestSeq || accountId !== getStoredUserId()) return
    const completedFromLatest = buildCompletedSkinProgressFromLatest(skinLatest)
    const latestBeatTask = (() => {
      if (!completedFromLatest || !skinLatest?.analyzedAt || !skinProgress) return false
      const latestTime = Date.parse(skinLatest.analyzedAt)
      const taskTime = Date.parse(skinProgress.createdAt || skinProgress.updatedAt || '')
      return Number.isFinite(latestTime) && (!Number.isFinite(taskTime) || latestTime >= taskTime)
    })()
    const effectiveSkinProgress = (skinStillRunning && latestBeatTask && completedFromLatest)
      ? { ...completedFromLatest, taskId: skinProgress?.taskId }
      : (skinProgress || completedFromLatest)
    const rawDeepPercent = normalizePercent(
      generationTargetPercentForProgress('deep-report', deepProgress),
    )
    const rawSkinPercent = normalizePercent(
      generationTargetPercentForProgress('skin-diary', effectiveSkinProgress),
    )
    const currentSkinCard = currentCards.find((item) => item.kind === 'skin-diary')
    const deepDone = isGenerationProgressCompleted(deepProgress?.status)
    const deepFailed = isGenerationProgressFailed(deepProgress?.status)
    const deepTerminal = deepDone || deepFailed
    const deepStorageKey = deepProgress
      ? getGenerationProgressDisplayStorageKey('deep-report', {
        taskId: deepProgress.taskId,
        reportId: deepProgress.reportId,
        resultId: deepProgress.resultId,
        stageCode: GENERATION_PROGRESS_DISPLAY_STAGE_CODE,
        surface: GENERATION_PROGRESS_DISPLAY_SURFACE,
      })
      : ''
    const deepTargetProgress = generationAnimationCeiling(
      'deep-report',
      deepProgress?.stageCode,
      deepProgress?.status,
      rawDeepPercent,
      deepDone,
    )
    const storedDeepProgress = readDeepReportDisplayProgress(deepStorageKey)
    const currentDeepProgress = host._generationProgressDisplayTargets['deep-report']?.storageKey === deepStorageKey
      ? normalizePercent(currentDeepCard?.progress)
      : 0
    const deepDisplayPercent = deepProgress
      ? Math.max(
        rawDeepPercent,
        generationDisplayStartPercent(Math.max(currentDeepProgress, storedDeepProgress), deepTargetProgress),
      )
      : undefined
    const effectiveDeepDisplayPercent = deepProgress
      ? deepDone
        ? 100
        : deepFailed
          ? rawDeepPercent
          : deepStorageKey
            ? saveDeepReportDisplayProgress(
              deepStorageKey,
              deepDisplayPercent || GENERATION_DISPLAY_INITIAL_PROGRESS,
              deepTargetProgress,
            )
            : rawDeepPercent
      : undefined
    const skinCompleted = isGenerationProgressCompleted(effectiveSkinProgress?.status)
    const skinFailed = isGenerationProgressFailed(effectiveSkinProgress?.status)
    const skinStorageKey = effectiveSkinProgress && !skinCompleted && !skinFailed
      ? getGenerationProgressDisplayStorageKey('skin-diary', {
        taskId: effectiveSkinProgress.taskId,
        resultId: effectiveSkinProgress.resultId,
        stageCode: GENERATION_PROGRESS_DISPLAY_STAGE_CODE,
        surface: GENERATION_PROGRESS_DISPLAY_SURFACE,
      })
      : ''
    const skinTargetProgress = generationAnimationCeiling(
      'skin-diary',
      effectiveSkinProgress?.stageCode,
      effectiveSkinProgress?.status,
      rawSkinPercent,
      skinCompleted,
    )
    const storedSkinProgress = readDeepReportDisplayProgress(skinStorageKey)
    const currentSkinProgress = host._generationProgressDisplayTargets['skin-diary']?.storageKey === skinStorageKey
      ? normalizePercent(currentSkinCard?.progress)
      : 0
    const skinDisplayPercent = effectiveSkinProgress
      ? skinCompleted
        ? 100
        : skinFailed
          ? rawSkinPercent
          : skinStorageKey
            ? saveDeepReportDisplayProgress(
              skinStorageKey,
              Math.max(
                rawSkinPercent,
                generationDisplayStartPercent(Math.max(currentSkinProgress, storedSkinProgress), skinTargetProgress),
              ),
              skinTargetProgress,
            )
            : rawSkinPercent
      : undefined
    const cards = host._visibleProgressCards(buildGenerationProgressCards(
      deepProgress || null,
      effectiveDeepDisplayPercent,
      effectiveSkinProgress || null,
      skinDisplayPercent,
      cabinetTask,
    ))
    if ((!skinResult.ok || skinLatestFailed) && !cards.some((item) => item.kind === 'skin-diary')) {
      const existingSkinCard = (host.data.generationProgressCards || [])
        .find((item) => item.kind === 'skin-diary')
      if (
        existingSkinCard
        && !hasViewedCompletedProgress(completedGenerationProgressViewKeys(existingSkinCard))
      ) {
        cards.push(existingSkinCard)
      }
    }
    const displayTargets: Record<string, GenerationProgressDisplayTarget> = {}
    if (deepProgress && !deepTerminal && deepStorageKey) {
      displayTargets['deep-report'] = {
        storageKey: deepStorageKey,
        target: deepTargetProgress,
      }
    }
    if (
      effectiveSkinProgress
      && !skinCompleted
      && !skinFailed
      && skinStorageKey
    ) {
      displayTargets['skin-diary'] = {
        storageKey: skinStorageKey,
        target: skinTargetProgress,
      }
    }
    host._generationProgressDisplayTargets = displayTargets
    host._applyProgressUi(
      cards,
      undefined,
      host._msgListHeightsDataForInputStrip(
        host.data.pendingImages.length > 0,
        cards.length > 0,
        host.data.fromHub ? host._hubProcessCardCount(cards) : 0,
      ),
      () => {
        host._scheduleMessageListViewportSync(0)
      },
    )
    scheduleCabinetCompletedProgressDismiss(host)
    if (Object.keys(displayTargets).length) {
      startGenerationProgressAnimation(host)
    } else {
      stopGenerationProgressAnimation(host)
    }
  } catch (err) {
    console.warn('[chat-detail][generation-progress] refresh failed', err)
  }
}

export function markHubResultOpened(
  card?: { taskId?: string; cardId?: string; reportId?: string; resultId?: string } | null,
): void {
  if (!card) return
  markHubTaskViewed(...hubResultViewKeys(card as HubFunctionCardView))
}

export function updateHubResultCard(
  host: GenerationProgressHost,
  msgKey: string,
  update: (card: HubFunctionCardView) => HubFunctionCardView,
): void {
  if (!msgKey) return
  const messages = host._hubWorkingMessages().map((message) => (
    message.msgKey === msgKey && message.hubResultCard
      ? { ...message, hubResultCard: update(message.hubResultCard) }
      : message
  ))
  const current = messages.find((message) => message.msgKey === msgKey)?.hubResultCard
  if (current) {
    const cardKey = hubResultMessageKey(current)
    host._serverHubCards = (host._serverHubCards || []).map((serverCard) => (
      serverCard.cardKind === 'result' && hubResultMessageKey(serverCard) === cardKey ? current : serverCard
    ))
  }
  host._hubFullTimeline = messages
  host._setMessages(messages, undefined, () => host._scheduleMessageListViewportSync(0))
}

export async function openCompletedCabinetProduct(
  host: GenerationProgressHost,
  card: GenerationProgressCard,
): Promise<void> {
  let loadingOpen = true
  const closeOpeningLoading = () => {
    if (!loadingOpen) return
    loadingOpen = false
    wx.hideLoading()
  }
  wx.showLoading({ title: '打开中', mask: false })
  try {
    let productId = String(card.resultId || card.reportId || '').trim()
    let inCabinet = false
    if (card.taskId) {
      const response = await SkincareCabinetApi.getResearchProduct(card.taskId)
      const mappedId = response.code === 0 ? String(response.data?.id || '').trim() : ''
      if (mappedId) productId = mappedId
      inCabinet = response.code === 0 && response.data?.inCabinet === true
    }
    if (!productId || productId === '0' || !/^[A-Za-z0-9_-]+$/.test(productId)) {
      throw new Error('产品结果暂不可用，请稍后重试')
    }
    host._rememberHubCardReturn(card)
    if (inCabinet) {
      try {
        wx.setStorageSync(SKINCARE_PRODUCT_LIST_FOCUS_ID_STORAGE_KEY, productId)
        wx.setStorageSync(SKINCARE_CABINET_FOCUS_RETURN_ROUTE_STORAGE_KEY, '/pages/chat-detail/index')
      } catch (_) { console.debug('[generation-progress-controller]', _) }
      wx.switchTab({
        url: '/pages/skincare-cabinet/index',
        success: () => {
          closeOpeningLoading()
          markHubResultOpened(card)
        },
        fail: () => {
          closeOpeningLoading()
          try {
            wx.removeStorageSync(SKINCARE_PRODUCT_LIST_FOCUS_ID_STORAGE_KEY)
            wx.removeStorageSync(SKINCARE_CABINET_FOCUS_RETURN_ROUTE_STORAGE_KEY)
          } catch (_) { console.debug('[generation-progress-controller]', _) }
          host._forgetHubTempReturn()
          wx.showToast({ title: '打开失败，请重试', icon: 'none' })
        },
        complete: () => { host._generationProgressNavigating = false },
      })
      return
    }
    wx.navigateTo({
      url: `/pages/skincare-cabinet/product-entry/index?id=${encodeURIComponent(productId)}&from=agent`,
      success: () => {
        closeOpeningLoading()
        markHubResultOpened(card)
      },
      fail: () => {
        closeOpeningLoading()
        host._forgetHubTempReturn()
        wx.showToast({ title: '打开失败，请重试', icon: 'none' })
      },
      complete: () => { host._generationProgressNavigating = false },
    })
  } catch (error) {
    closeOpeningLoading()
    host._generationProgressNavigating = false
    wx.showToast({ title: error instanceof Error ? error.message : '打开失败，请重试', icon: 'none' })
  }
}

export async function resolveCompletedSkinDiaryRecordId(
  card: GenerationProgressCard,
  taskResult: { renderViewId?: string; contentId?: string } | null,
): Promise<string> {
  const renderViewId = String(taskResult?.renderViewId || '').trim()
  const expectedContentId = String(taskResult?.contentId || '').trim()
  if (renderViewId) {
    const detailRes = await SkinDiaryApi.getDetail(renderViewId, {
      showLoading: false,
      showError: false,
    })
    const detailContentId = String(detailRes.data?.contentId || '').trim()
    if (
      detailRes.code === 0
      && detailRes.data
      && (!expectedContentId || !detailContentId || detailContentId === expectedContentId)
    ) {
      return renderViewId
    }
  }

  const historyRes = await SkinDiaryApi.listHistory(
    { pageNo: 1, pageSize: 100 },
    { showLoading: false, showError: false },
  )
  if (historyRes.code !== 0) return ''
  const records = (historyRes.data?.list || [])
    .map((item) => toHistoryListItem(item))
    .filter((item): item is HistoryListItem => Boolean(item))
  const cardIds = resolveSkinDiaryDetailIds('', '', [card.resultId, card.reportId])
  const contentCandidates = expectedContentId ? [expectedContentId] : cardIds
  for (const contentId of contentCandidates) {
    const matched = records.find((record) => String(record.contentId || '').trim() === contentId)
    if (matched) return String(matched.historyRecordId)
  }
  if (expectedContentId) return ''
  for (const recordId of cardIds) {
    const matched = records.find((record) => String(record.historyRecordId) === recordId)
    if (matched) return String(matched.historyRecordId)
  }
  return ''
}

export async function openCompletedSkinDiary(
  host: GenerationProgressHost,
  card?: GenerationProgressCard,
): Promise<void> {
  const resetNavigationLock = () => {
    host._generationProgressNavigating = false
  }
  let loadingOpen = true
  const closeOpeningLoading = () => {
    if (!loadingOpen) return
    loadingOpen = false
    wx.hideLoading()
  }
  wx.showLoading({ title: '打开中', mask: false })
  try {
    if (!card) throw new Error('SKIN_DIARY_CARD_MISSING')
    const taskResult = card.taskId
      ? await TaskApi.getResult(card.taskId, {
        showLoading: false,
        showError: false,
      }).then((res) => (res.code === 0 ? res.data : null)).catch(() => null)
      : null
    let detailId = await resolveCompletedSkinDiaryRecordId(card, taskResult)
    if (!detailId) {
      const latestRes = await SkinDiaryApi.getLatest({ showLoading: false, showError: false }).catch(() => null)
      detailId = String(latestRes?.data?.contentId || '').trim()
    }
    if (detailId) {
      setPendingSkinDiaryOpenRecordId(detailId)
    }
    setNextPageTrigger('chat_detail.result_card_click', 'page.skin_diary_home')
    host._rememberHubCardReturn(card)
    wx.switchTab({
      url: '/pages/skin-diary/index',
      success: () => {
        closeOpeningLoading()
        markHubResultOpened(card)
        markCompletedProgressViewed(completedGenerationProgressViewKeys(card))
        if (!detailId) {
          wx.showToast({ title: '肌肤日记正在同步中', icon: 'none' })
        }
      },
      fail: (err) => {
        closeOpeningLoading()
        takePendingSkinDiaryOpenRecordId()
        host._forgetHubTempReturn()
        resetNavigationLock()
        console.error('[chat-detail][generation-progress] open skin diary failed', err)
        wx.showToast({ title: '暂时无法打开肌肤日记', icon: 'none' })
      },
    })
  } catch (err) {
    closeOpeningLoading()
    resetNavigationLock()
    console.error('[chat-detail][generation-progress] open completed skin diary failed', err)
    wx.showToast({ title: '暂时无法打开肌肤日记', icon: 'none' })
  }
}

export async function openCompletedSkinAnalysis(
  host: GenerationProgressHost,
  card: HubFunctionCardView,
  msgKey: string,
): Promise<void> {
  const taskId = String(card.taskId || '').trim()
  if (!taskId) {
    wx.showToast({ title: '暂时无法加载肤况分析', icon: 'none' })
    return
  }
  if (card.skinAnalysisExpanded) {
    updateHubResultCard(host, msgKey, (current) => ({
      ...current,
      skinAnalysisExpanded: false,
      primaryLabel: '查看',
    }))
    return
  }
  if (card.skinAnalysisDetail) {
    updateHubResultCard(host, msgKey, (current) => ({
      ...current,
      skinAnalysisExpanded: true,
      primaryLabel: '收起',
    }))
    markHubResultOpened(card)
    return
  }
  if (host._skinAnalysisOpeningTaskIds.has(taskId)) return
  host._skinAnalysisOpeningTaskIds.add(taskId)
  updateHubResultCard(host, msgKey, (current) => ({
    ...current,
    skinAnalysisLoading: true,
    primaryLabel: '加载中…',
  }))
  try {
    const response = await SkinAnalysisApi.getByTask(taskId)
    const detail = response.code === 0 ? response.data : null
    if (!detail) throw new Error('SKIN_ANALYSIS_UNAVAILABLE')
    updateHubResultCard(host, msgKey, (current) => ({
      ...current,
      skinAnalysisLoading: false,
      skinAnalysisExpanded: true,
      skinAnalysisDetail: {
        content: detail.content || current.body,
        results: detail.results,
        advice: detail.advice,
      },
      primaryLabel: '收起',
    }))
    markHubResultOpened(card)
  } catch (err) {
    console.error('[chat-detail][skin-analysis] open result failed', err)
    updateHubResultCard(host, msgKey, (current) => ({
      ...current,
      skinAnalysisLoading: false,
      primaryLabel: '查看',
    }))
    wx.showToast({ title: '暂时无法加载肤况分析', icon: 'none' })
  } finally {
    host._skinAnalysisOpeningTaskIds.delete(taskId)
  }
}

export async function openCompletedDeepReport(
  host: GenerationProgressHost,
  card?: GenerationProgressCard,
): Promise<void> {
  const resetNavigationLock = () => {
    host._generationProgressNavigating = false
  }
  let loadingOpen = true
  const closeOpeningLoading = () => {
    if (!loadingOpen) return
    loadingOpen = false
    wx.hideLoading()
  }
  wx.showLoading({ title: '打开中', mask: false })
  try {
    if (!card) throw new Error('DEEP_REPORT_CARD_MISSING')
    const taskResult = card.taskId
      ? await TaskApi.getResult(card.taskId, {
        showLoading: false,
        showError: false,
      }).then((res) => (res.code === 0 ? res.data : null)).catch(() => null)
      : null
    const candidates = uniqueDetailIds(
      resolveDeepReportDetailId(
        taskResult?.renderViewId || card.reportId || card.resultId,
        taskResult?.taskId || card.taskId,
      ),
      card.reportId,
      card.resultId,
      taskResult?.renderViewId,
      taskResult?.contentId,
    )
    let detailId = ''
    for (const candidateId of candidates) {
      const detailResp = await DeepReportApi.getReport(candidateId, {
        showLoading: false,
        showError: false,
      })
      if (detailResp.code === 0 && detailResp.data) {
        detailId = candidateId
        break
      }
    }
    if (!detailId) throw new Error('DEEP_REPORT_DETAIL_UNAVAILABLE')
    setNextPageTrigger('chat_detail.result_card_click', 'page.deep_report')
    host._rememberHubCardReturn(card)
    wx.navigateTo({
      url: `/package-report/pages/deep-report/index?reportId=${encodeURIComponent(detailId)}${host._agentReturnQuery()}`,
      success: () => {
        closeOpeningLoading()
        markHubResultOpened(card)
        markCompletedProgressViewed(completedGenerationProgressViewKeys(card))
      },
      fail: () => {
        closeOpeningLoading()
        host._forgetHubTempReturn()
        resetNavigationLock()
        wx.showToast({ title: '暂时无法打开报告', icon: 'none' })
      },
    })
  } catch (err) {
    closeOpeningLoading()
    resetNavigationLock()
    console.error('[chat-detail][generation-progress] open completed deep report failed', err)
    wx.showToast({ title: '暂时无法打开报告', icon: 'none' })
  }
}

export function handleGenerationProgressTap(
  host: GenerationProgressHost,
  e: WechatMiniprogram.TouchEvent,
): void {
  const rawKind = String(e.currentTarget.dataset.kind || '')
  const msgKey = String(e.currentTarget.dataset.msgKey || '').trim()
  if (rawKind === 'skin-analysis') {
    const card = msgKey
      ? (host.data.messages || []).find((item) => item.msgKey === msgKey)?.hubResultCard
      : undefined
    if (card) void openCompletedSkinAnalysis(host, card, msgKey)
    return
  }
  const kind = rawKind as GenerationProgressKind
  if (kind !== 'deep-report' && kind !== 'skin-diary' && kind !== 'skincare-cabinet') return
  const card = host.data.fromHub
    ? host._resolveProgressCardFromTap(e)
    : (host.data.generationProgressCards || []).find((item) => item.kind === kind)
  if (!card?.interactive) return
  if (host._generationProgressNavigating) return
  trackAction('chat_detail.result_card_click', {
    value: kind === 'deep-report' ? 'deep_report' : kind === 'skin-diary' ? 'skin_diary' : 'skincare_cabinet',
  })
  host._generationProgressNavigating = true
  const resetNavigationLock = () => {
    host._generationProgressNavigating = false
  }
  host.setData({ showAttach: false })
  if (kind === 'skincare-cabinet') {
    host._rememberHubCardReturn(card)
    if (card?.status === 'completed') {
      void openCompletedCabinetProduct(host, card)
    } else if (card?.status === 'failed' || card?.status === 'cancelled') {
      wx.navigateTo({
        url: `/pages/skincare-cabinet/recognize/index${host.data.fromHub ? '?from=agent' : ''}`,
        fail: () => {
          host._forgetHubTempReturn()
          resetNavigationLock()
        },
      })
    } else {
      resetNavigationLock()
      wx.showToast({ title: card?.label || '正在识别护肤品', icon: 'none' })
    }
    return
  }
  const tapAction = String(e?.currentTarget?.dataset?.action || '').trim()
  if (kind === 'deep-report' && card?.status === 'completed' && tapAction !== 'progress') {
    void openCompletedDeepReport(host, card)
    return
  }
  if (kind === 'skin-diary' && card?.status === 'completed' && tapAction !== 'progress') {
    void openCompletedSkinDiary(host, card)
    return
  }
  const reportIdQuery = kind === 'deep-report' && card?.reportId
    ? `&reportId=${encodeURIComponent(card.reportId)}`
    : ''
  setNextPageTrigger(
    'chat_detail.result_card_click',
    kind === 'deep-report'
      ? 'page.generation_progress.deep_report'
      : 'page.generation_progress.skin_diary',
  )
  host._rememberHubCardReturn(card)
  wx.navigateTo({
    url: `/pages/generation-progress/index?kind=${kind}${reportIdQuery}${host._agentReturnQuery()}`,
    fail: () => {
      host._forgetHubTempReturn()
      resetNavigationLock()
      wx.showToast({ title: '暂时无法打开进度页', icon: 'none' })
    },
  })
}
