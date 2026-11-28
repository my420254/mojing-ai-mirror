import { presentChatPhotos } from '../../../utils/chat-photo-presentation'
import { type HardwareDialogueHandoff, hardwareDialogueHandoffMsgKey } from '../../../utils/hardware-dialogue-handoff'
import { isHardwarePresentationMessage } from '../../../utils/hardware-dialogue-segments'
import {
  HUB_DAILY_GREETING_MSG_KEY,
  HUB_DAILY_INFO_HINT,
  HUB_DAILY_SUGGESTIONS,
  buildDailyInfoFromTimeline,
  hubDailyPreambleFromCopy,
  readHubViewedTaskIds,
  type HubPreamble,
} from '../../../utils/hub-entry-state'
import {
  collapseDuplicateHubResultMessages,
  dedupeHubProcessCards,
  dedupeHubResultCards,
  expandHubResultCardsForHistory,
  filterDurableHubHistoryMessages,
  filterProcessCardsCoveredByResults,
  hubProcessIdentity,
  hubProcessMessageKey,
  hubProcessTaskId,
  hubResultCardsMatch,
  hubResultMessageKey,
  isCompletedDecisionCard,
  isDismissedHubInfoMessage,
  isFinishedHubProcessCard,
  liveTaskCoveredByResults,
  mapGenerationProgressToHubFunctionCards,
  mapServerFunctionCard,
  resultMatchesUnreadTask,
  selectHubFirstScreenMessages,
  splitHubFunctionCards,
  upsertHubProcessMessages,
  upsertHubResultMessages,
  type HubFunctionCardView,
} from '../../../utils/hub-function-card'
import { writeHubResultCache } from '../../../utils/hub-result-cache'
import { dismissTaskCard, isDismissedTaskCard } from '../../../utils/hub-task-dismissal'
import { historyWindow, previousHistoryDay } from '../../../utils/hub-history-window'
import {
  HUB_PLACEHOLDER_OPEN,
  computeHubWindowStartIndex,
  hubPlaceholderForPhase,
  hubSuggestionsForPhase,
  resolveHubRoundPhase,
  resolvePreviousRoundChrome,
  sliceHubCurrentRound,
  stripTimeMessages,
  type HubRoundPhase,
} from '../../../utils/hub-turn-state'
import { getStoredUserId } from '../../../utils/user-info'
import {
  enrichAiBubbleFlags,
  sortConversationByTime,
  withTimeDividers,
  writeGenieMessagesCache,
  type ChatMessage,
  type GenerationProgressCard,
  type GenerationProgressKind,
} from '../session-helpers'
import { derivePendingDecisionBanner } from './hub-decision-controller'

export interface HubCardHost {
  _historySessionId: string
  _serverHubCards: HubFunctionCardView[]
  _liveDecisionCardTimes: Record<string, number>
  _dismissedPendingDecisionCardIds?: Set<string>
  _hubDismissedInfoKeys: Set<string>
  _hubFullTimeline: ChatMessage[]
  _hubViewingHistory: boolean
  _hubPreambleDismissed: boolean
  _hubWindowStartKey: string
  _hubHistoryStartMs: number
  _hubEntryBoundaryMs: number
  _hubHistoryTotal: number
  _hardwareSegmentsMore: boolean
  _hubMirrorHistory: { sessionId: string; page: number; more: boolean; oldest: number } | null
  _photoCompactOverrides: Record<string, boolean>
  _generationProgressDisplayTargets: Record<string, unknown>
  data: {
    type?: string
    fromHub?: boolean
    messages: ChatMessage[]
    genieSending?: boolean
    genieAwaitingFirstVisibleToken?: boolean
    historyPageNo: number
    hubEntryState?: string
    hubPreamble?: HubPreamble | null
    generationProgressCards?: GenerationProgressCard[]
  }
  setData: (patch: Record<string, unknown>, cb?: () => void) => void
  _hubWorkingMessages: () => ChatMessage[]
  _setMessages: (messages: ChatMessage[], extra?: Record<string, unknown>, cb?: () => void) => void
  _applyProgressUi: (
    cards: GenerationProgressCard[],
    baseMessages?: ChatMessage[],
    extra?: Record<string, unknown>,
    cb?: () => void,
  ) => void
  _activeHardwareHandoff: () => HardwareDialogueHandoff | null
  _ensureHubDailyGreetingMessage: (messages: ChatMessage[]) => ChatMessage[]
  _ensureHubHardwareHandoffMessage: (
    messages: ChatMessage[],
    handoff: HardwareDialogueHandoff | null,
  ) => ChatMessage[]
  _composeHardwareMessages: (messages: ChatMessage[]) => ChatMessage[]
  _hardwareHistoryDayMessages: () => Array<{ sentAtMs?: number }>
  _hubLayoutFrom: (patch: Record<string, unknown>) => Record<string, unknown>
  _scheduleMessageListViewportSync: (delayMs?: number) => void
  startGenerationProgressAnimation: () => void
  stopGenerationProgressAnimation: () => void
  _persistDismissedTaskCard?: (taskId: string) => Promise<void>
  hideCompletedProgressCardAfterView: (card: GenerationProgressCard) => void
}

export function isCardDismissedForHost(
  host: Pick<HubCardHost, '_historySessionId'>,
  card?: { cardKind?: string; taskId?: string; cardId?: string; failed?: boolean; status?: string },
): boolean {
  return isDismissedTaskCard(String(getStoredUserId() || ''), host._historySessionId || '', card)
}

export function rememberServerHubCard(host: HubCardHost, view: HubFunctionCardView): void {
  if (isCardDismissedForHost(host, view)) return
  if (
    isDismissedHubInfoMessage(
      { role: 'hub_card', msgKey: hubProcessMessageKey(view), hubFunctionCard: view },
      host._hubDismissedInfoKeys,
    )
  ) {
    return
  }
  if (isFinishedHubProcessCard(view)) {
    const next = (host._serverHubCards || []).filter((item) => {
      if (item.cardKind !== 'task' || item.failed) return true
      if (hubProcessIdentity(item) === hubProcessIdentity(view)) return false
      if (view.taskId && item.taskId === view.taskId) return false
      if (item.sourceKind === view.sourceKind && !item.failed) return false
      return true
    })
    host._serverHubCards = next
    return
  }
  const key = view.cardKind === 'result' ? hubResultMessageKey(view) : hubProcessMessageKey(view)
  const next = (host._serverHubCards || []).filter((item) => {
    if (view.cardKind === 'result' && item.cardKind === 'task' && !item.failed && item.sourceKind === view.sourceKind) {
      return !liveTaskCoveredByResults(item.sourceKind, hubProcessTaskId(item), [view])
    }
    if (view.cardKind === 'result' && view.taskId && item.taskId === view.taskId && item.cardKind === 'task') return false
    if (view.cardKind !== 'result' && item.cardKind !== 'result') {
      if (hubProcessIdentity(item) === hubProcessIdentity(view)) return false
      if (
        view.cardKind === 'task'
        && !view.failed
        && item.cardKind === 'task'
        && !item.failed
        && item.sourceKind === view.sourceKind
      ) {
        return false
      }
    }
    const itemKey = item.cardKind === 'result' ? hubResultMessageKey(item) : hubProcessMessageKey(item)
    if (view.cardKind === 'result' && item.cardKind === 'result' && hubResultCardsMatch(item, view)) return false
    return itemKey !== key
  })
  host._serverHubCards = [...next, view]
}

export function withServerHubCards(host: HubCardHost, messages: ChatMessage[]): ChatMessage[] {
  const process = (host._serverHubCards || []).filter((item) => item.cardKind !== 'result')
  const results = (host._serverHubCards || []).filter((item) => item.cardKind === 'result')
  const merged = upsertHubResultMessages(
    upsertHubProcessMessages(messages, dedupeHubProcessCards(process)),
    dedupeHubResultCards(results),
  )
  const live = host._liveDecisionCardTimes || {}
  return [
    ...merged.filter((item) => !live[item.msgKey || '']),
    ...merged
      .filter((item) => Boolean(live[item.msgKey || '']))
      .map((item) => ({ ...item, sentAtMs: live[item.msgKey || ''] })),
  ]
}

export function applyServerFunctionCard(host: HubCardHost, raw: unknown, occurredAtMs = 0): void {
  let view = mapServerFunctionCard(raw)
  if (!view) return
  if (view.cardKind === 'result' && occurredAtMs > 0) view = { ...view, occurredAtMs }
  if (view.cardKind === 'decision' && view.decisionStatus !== 'done') {
    const key = hubProcessMessageKey(view)
    host._liveDecisionCardTimes[key] = host._liveDecisionCardTimes[key] || Date.now()
  } else if (isCompletedDecisionCard(view)) {
    delete host._liveDecisionCardTimes[hubProcessMessageKey(view)]
  }
  rememberServerHubCard(host, view)
  if (host.data.fromHub) {
    const cards =
      view.cardKind === 'result'
        ? (host.data.generationProgressCards || []).filter(
            (card) =>
              card.status === 'completed'
              || card.status === 'failed'
              || card.status === 'cancelled'
              || !liveTaskCoveredByResults(card.kind, card.taskId, [view]),
          )
        : (host.data.generationProgressCards || [])
    host._applyProgressUi(cards, host._hubWorkingMessages(), undefined, () => {
      host._scheduleMessageListViewportSync(0)
    })
    if (view.cardKind === 'result') {
      const nextTargets = { ...host._generationProgressDisplayTargets }
      delete nextTargets[view.sourceKind]
      host._generationProgressDisplayTargets = nextTargets
      if (Object.keys(nextTargets).length) host.startGenerationProgressAnimation()
      else host.stopGenerationProgressAnimation()
    }
    return
  }
  host.setData(
    { messages: withServerHubCards(host, host.data.messages as ChatMessage[]) },
    () => {
      host._scheduleMessageListViewportSync(0)
    },
  )
}

export function buildHubProgressUi(
  host: HubCardHost,
  cards: GenerationProgressCard[],
  baseMessages?: ChatMessage[],
) {
  cards = cards.filter((card) => !isCardDismissedForHost(host, card))
  if (!host.data.fromHub) {
    const serverCards = host._serverHubCards || []
    const nextMessages =
      serverCards.length > 0
        ? withServerHubCards(host, baseMessages || (host as unknown as { data: { messages?: ChatMessage[] } }).data?.messages || [])
        : undefined
    return {
      generationProgressCards: cards,
      hubFunctionCards: [] as HubFunctionCardView[],
      ...(nextMessages ? { messages: nextMessages } : {}),
    }
  }
  const views = mapGenerationProgressToHubFunctionCards(cards)
  const { processCards } = splitHubFunctionCards(views)
  const serverProcess = (host._serverHubCards || []).filter(
    (item) => item.cardKind !== 'result' && !isCardDismissedForHost(host, item),
  )
  const serverResults = (host._serverHubCards || []).filter((item) => item.cardKind === 'result')
  const allResults = dedupeHubResultCards(serverResults)
  const visibleProcess = filterProcessCardsCoveredByResults(
    dedupeHubProcessCards([...serverProcess, ...processCards]),
    allResults,
  ).filter(
    (card) =>
      !isDismissedHubInfoMessage(
        { role: 'hub_card', msgKey: hubProcessMessageKey(card), hubFunctionCard: card },
        host._hubDismissedInfoKeys,
      ),
  )
  const processMessages = upsertHubProcessMessages(
    stripTimeMessages(baseMessages || host._hubWorkingMessages()),
    visibleProcess,
  )
  const visibleCards = cards.filter((card) => {
    if (card.status === 'completed' || card.status === 'failed' || card.status === 'cancelled') return true
    return !liveTaskCoveredByResults(card.kind, card.taskId, allResults)
  })
  return {
    generationProgressCards: visibleCards,
    hubFunctionCards: [] as HubFunctionCardView[],
    messages: sortConversationByTime(upsertHubResultMessages(processMessages, allResults)),
  }
}

export function publishHubMessages(
  host: HubCardHost,
  full: ChatMessage[],
  extra?: Record<string, unknown>,
  callback?: () => void,
): void {
  full = full.filter(
    (message) => !isHardwarePresentationMessage(message) && !isCardDismissedForHost(host, message.hubFunctionCard),
  )
  const handoff = host._activeHardwareHandoff()
  const timeline = host._ensureHubDailyGreetingMessage(
    host._ensureHubHardwareHandoffMessage(
      filterDurableHubHistoryMessages(
        collapseDuplicateHubResultMessages(stripTimeMessages(full)),
        true,
        host._hubDismissedInfoKeys,
      ),
      handoff,
    ),
  )
  host._hubFullTimeline = timeline
  writeHubResultCache(String(getStoredUserId() || ''), host._historySessionId || '', timeline)
  writeGenieMessagesCache(timeline)
  let phase: HubRoundPhase = resolveHubRoundPhase(timeline)
  const hasRealMessages = timeline.some((item) => (
    item.role === 'user' || item.role === 'ai' || item.role === 'hub_result' || item.role === 'hub_card'
  ) && String(item.msgKey || '').trim() !== HUB_DAILY_GREETING_MSG_KEY)
  const dailyChrome =
    !host._hubViewingHistory
    && !hasRealMessages
    && host.data.hubEntryState === 'daily'
    && !host._hubPreambleDismissed
    && !handoff
  if (!host._hubViewingHistory) {
    if (handoff) host._hubWindowStartKey = hardwareDialogueHandoffMsgKey(handoff.sessionId)
    else if (dailyChrome) host._hubWindowStartKey = HUB_DAILY_GREETING_MSG_KEY
    const start = computeHubWindowStartIndex(timeline, host._hubWindowStartKey)
    host._hubWindowStartKey = timeline[start]?.msgKey || host._hubWindowStartKey
  }
  const viewed = readHubViewedTaskIds()
  const unreadTaskId = host.data.hubPreamble?.kind === 'result_ready' ? host.data.hubPreamble.taskId : ''
  const previousRound =
    !host._hubViewingHistory && host.data.hubEntryState === 'result_ready' && unreadTaskId
      ? resolvePreviousRoundChrome(timeline, unreadTaskId, host.data.hubPreamble?.title || '')
      : null
  let visibleRaw: ChatMessage[]
  if (host._hubViewingHistory) {
    if (host._hubWindowStartKey.startsWith('hub-turn-boundary-')) {
      visibleRaw = sliceHubCurrentRound(timeline, host._hubWindowStartKey)
    } else if (host._hubHistoryStartMs > 0) {
      visibleRaw = historyWindow(timeline, host._hubHistoryStartMs)
    } else {
      visibleRaw = timeline
    }
  } else {
    visibleRaw = sliceHubCurrentRound(timeline, host._hubWindowStartKey)
  }
  visibleRaw = selectHubFirstScreenMessages({
    timeline,
    currentRound: visibleRaw,
    viewingHistory: host._hubViewingHistory,
    entryState: String(host.data.hubEntryState || 'daily'),
    unreadTaskId,
    viewedTaskIds: viewed,
    entryBoundaryMs: host._hubEntryBoundaryMs,
    dismissedInfoKeys: host._hubDismissedInfoKeys,
  })
  visibleRaw = host._composeHardwareMessages(expandHubResultCardsForHistory(visibleRaw, true))
  if (!host._hubViewingHistory && !visibleRaw.length) {
    phase = host.data.hubEntryState === 'result_ready' ? 'result_closed' : 'new_blank'
  }
  const sending = Boolean(host.data.genieSending)
  const awaiting = Boolean(host.data.genieAwaitingFirstVisibleToken)
  const visible = withTimeDividers(
    enrichAiBubbleFlags(presentChatPhotos(visibleRaw, host._photoCompactOverrides, host._hubViewingHistory), {
      genieSending: extra && Object.prototype.hasOwnProperty.call(extra, 'genieSending')
        ? Boolean(extra.genieSending)
        : sending,
      awaitingFirstVisibleToken:
        extra && Object.prototype.hasOwnProperty.call(extra, 'genieAwaitingFirstVisibleToken')
          ? Boolean(extra.genieAwaitingFirstVisibleToken)
          : awaiting,
    }),
  )
  let dailyPreamble = host.data.hubPreamble
  if (dailyChrome) {
    const existingCopy =
      dailyPreamble?.kind === 'daily' && dailyPreamble.title
        ? {
            title: dailyPreamble.title,
            body: dailyPreamble.body || '',
            hint: dailyPreamble.hint || HUB_DAILY_INFO_HINT,
            expandable: Boolean(dailyPreamble.expandable),
          }
        : null
    const copy = existingCopy || buildDailyInfoFromTimeline(timeline)
    dailyPreamble = copy ? hubDailyPreambleFromCopy(copy) : null
  }
  const chips = (dailyChrome ? HUB_DAILY_SUGGESTIONS : hubSuggestionsForPhase(phase)).slice(0, 3)
  const pageMore =
    extra && Object.prototype.hasOwnProperty.call(extra, 'hasMoreHistory')
      ? Boolean(extra.hasMoreHistory)
      : host.data.historyPageNo * 40 < host._hubHistoryTotal
  const rest = { ...(extra || {}) }
  delete rest.hasMoreHistory
  delete rest.messages
  const hubPatch: Record<string, unknown> = {
    hubRoundPhase: phase,
    hubReadyResultVisible: Boolean(
      unreadTaskId
        && visibleRaw.some(
          (message) => message.role === 'hub_result' && resultMatchesUnreadTask(message.hubResultCard, unreadTaskId),
        ),
    ),
    hubViewingHistory: host._hubViewingHistory,
    hubPreviousRound: previousRound,
    placeholder: dailyChrome
      ? HUB_PLACEHOLDER_OPEN
      : hubPlaceholderForPhase(phase, host._hubViewingHistory),
    hasMoreHistory: (host._hubHistoryStartMs > 0 && previousHistoryDay([...timeline, ...host._hardwareHistoryDayMessages()], host._hubHistoryStartMs) > 0)
      || pageMore || host._hardwareSegmentsMore || Boolean(host._hubMirrorHistory?.more),
    ...rest,
    hubSuggestions: chips,
    pendingDecisionBanner: derivePendingDecisionBanner(
      timeline,
      visible,
      host._dismissedPendingDecisionCardIds,
    ),
    ...(dailyChrome ? { hubPreamble: dailyPreamble } : {}),
  }
  host.setData(
    {
      messages: visible,
      ...hubPatch,
      ...host._hubLayoutFrom(hubPatch),
    },
    () => {
      host._scheduleMessageListViewportSync(0)
      if (callback) callback()
    },
  )
}

export function handleHubFunctionCardSecondary(
  host: HubCardHost & { _runHubTaskAction: (e: WechatMiniprogram.TouchEvent, action: 'retry' | 'cancel') => Promise<void> },
  e: WechatMiniprogram.TouchEvent,
): void {
  const kind = String(e.currentTarget.dataset.kind || '') as GenerationProgressKind
  const msgKey = String(e.currentTarget.dataset.msgKey || '').trim()
  const action = String(e.currentTarget.dataset.action || '')
  if (action === 'cancel') {
    void host._runHubTaskAction(e, 'cancel')
    return
  }
  if (msgKey && !kind) {
    host._setMessages(host._hubWorkingMessages().filter((item) => item.msgKey !== msgKey))
    return
  }
  if (msgKey && action === 'dismiss') {
    const cardHost = host._hubWorkingMessages().find((message) => message.msgKey === msgKey)
    const dismissed = cardHost?.hubFunctionCard
    if (dismissed?.cardKind === 'task' && dismissed.failed) {
      dismissTaskCard(String(getStoredUserId() || ''), host._historySessionId || '', dismissed)
      host._serverHubCards = (host._serverHubCards || []).filter((card) => !isCardDismissedForHost(host, card))
    }
    const taskId = String(e.currentTarget.dataset.taskId || dismissed?.taskId || '').trim()
    if (taskId) void host._persistDismissedTaskCard?.(taskId)
    const reportId = String(e.currentTarget.dataset.reportId || '').trim()
    const cards = (host.data.generationProgressCards || []).filter((item) => {
      if (item.kind !== kind) return true
      if (taskId && item.taskId) return item.taskId !== taskId
      if (reportId && item.reportId) return item.reportId !== reportId
      return false
    })
    host._applyProgressUi(
      cards,
      host._hubWorkingMessages().filter((item) => item.msgKey !== msgKey),
    )
    return
  }
  const card = (host.data.generationProgressCards || []).find((item) => item.kind === kind)
  if (!card) return
  host.hideCompletedProgressCardAfterView(card)
}
