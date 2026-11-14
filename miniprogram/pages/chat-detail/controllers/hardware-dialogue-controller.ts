import { ChatApi, type ChatMessageVO, type HardwareDialogueSegment } from '../../../api/chat'
import { splitChatHistoryAiToBubbleTexts } from '../../../utils/ai-protocol-stream'
import { stripTimeMessages } from '../../../utils/hub-turn-state'
import {
  createLatestRequestGuard,
  historyContainsPendingTurn,
} from '../../../utils/hardware-dialogue-refresh'
import {
  formatHardwareSegmentTime,
  HARDWARE_SEGMENT_KEY_PREFIX,
  hardwareSegmentHistoryView,
  isHardwarePresentationMessage,
} from '../../../utils/hardware-dialogue-segments'
import { getAccessToken } from '../../../utils/request'
import { getStoredUserId } from '../../../utils/user-info'

export interface MessageChunkEvent {
  sessionId: string
  messageId?: string
  text: string
  userText?: string
  final: boolean
  persisted?: boolean
  ingressId?: string
  seq?: number
}

export interface PendingHardwareTurn {
  sessionId: string
  messageId: string
  ingressId: string
  userText: string
  assistantText: string
  startedAt: number
  previousTurnId?: string
}

export interface HardwareHistoryFetchResult<TMessage = HardwareChatMessageBase> {
  ok: boolean
  sessionFound: boolean
  sessionId: string
  messages: TMessage[]
  msgKeys: Set<string>
  segments?: HardwareDialogueSegment[]
  currentTurn?: ChatMessageVO[]
  nextCursor?: string
  hasMore?: boolean
  serverNow?: string
}

export interface HardwareSegmentCardMeta {
  segmentId: string
  title: string
  preview: string
  timeLabel: string
  roundLabel: string
  expanded: boolean
  loading: boolean
  more: boolean
}

export interface HardwareChatMessageBase {
  role: string
  msgKey?: string
  msgType?: 'text' | 'image'
  content?: string
  sentAtMs?: number
  showThinking?: boolean
  thinkingOpen?: boolean
  hardwareSegment?: HardwareSegmentCardMeta
}

export interface HardwareDialogueHost<TMessage extends HardwareChatMessageBase = HardwareChatMessageBase> {
  data: {
    type: string
    fromHub: boolean
    messages: unknown[]
    hardwareSegmentsMore: boolean
    hardwareSegmentsLoading: boolean
  }
  _isUnloading: boolean
  _pageVisible: boolean
  _historyLoadInFlight: Promise<void> | null
  _hubHistoryRequestId: number
  _hubViewingHistory: boolean
  _hubHistoryStartMs: number
  _hubHistoryEndMs: number
  _hubWindowStartKey: string
  _hubHistoryGestureReady: boolean
  _hubHasLeftListTop: boolean
  _hubHistoryRevealBlockedUntil: number
  _hubEntryBoundaryMs: number
  _hubPreambleDismissed: boolean
  _hubNeedsRebootstrap: boolean

  _hardwareSegments: HardwareDialogueSegment[]
  _hardwareSegmentExpanded: Set<string>
  _hardwareSegmentMessages: Record<string, ChatMessageVO[]>
  _hardwareSegmentCursors: Record<string, string>
  _hardwareSegmentLoading: Set<string>
  _hardwareSegmentsCursor: string
  _hardwareSegmentsMore: boolean
  _hardwareSegmentsLoadMore: boolean
  _hardwareLiveTurnId: string
  _hardwareLiveMessages: TMessage[]
  _hardwareRetainedMessages: TMessage[]
  _hardwarePageBaseline: Map<string, HardwareDialogueSegment> | null
  _hardwareLiveSegmentIds: Set<string>
  _hardwareAppHideHandler: (() => void) | null
  _hardwareShowLatestOnRefresh: boolean
  _hardwareCollapseOnConfirm: boolean
  _hardwareAccountId: string
  _hardwareSessionId: string
  _hardwareMsgKeys: Set<string>
  _streamingHardwareKey: string
  _hardwareStreamText: string
  _hardwareUserText: string
  _hardwarePendingTurn: PendingHardwareTurn | null
  _hardwareAwaitingPersistence: boolean
  _hardwareLastChunkAt: number
  _hardwareSettledIngressIds: Set<string>
  _hardwareLastSeqByIngress: Record<string, number>
  _hardwareRefreshGuard: ReturnType<typeof createLatestRequestGuard>
  _hardwareRefreshQueued: boolean

  setData: (patch: Record<string, unknown>, cb?: () => void) => void
  _setMessages: (messages: TMessage[], opts?: { scrollToId?: string }) => void
  _hubWorkingMessages: () => TMessage[]
  _requestRealtimeMessageSync: (scope?: 'app' | 'hardware') => void
  _revealHubHistoryDay: (target?: string, requestedDay?: number) => Promise<void>
  _mapHistoryVosToMessages: (rows: ChatMessageVO[]) => TMessage[]
  _sortConversationByTime: (messages: TMessage[]) => TMessage[]
  _parseSendTimeMs: (raw: unknown) => number
  _stripFirstTokenContextPrefix: (text: string) => string
}

function currentVisibleMessages<TMessage extends HardwareChatMessageBase>(
  host: HardwareDialogueHost<TMessage>,
): TMessage[] {
  return host.data.fromHub
    ? host._hubWorkingMessages()
    : (host.data.messages as TMessage[])
}

export function markHardwareIngressSettled<TMessage extends HardwareChatMessageBase>(
  host: HardwareDialogueHost<TMessage>,
  ingressId: string,
): void {
  const id = String(ingressId || '').trim()
  if (!id || id === 'live') return
  host._hardwareSettledIngressIds.add(id)
  if (host._hardwareSettledIngressIds.size <= 40) return
  const first = host._hardwareSettledIngressIds.values().next().value
  if (first) host._hardwareSettledIngressIds.delete(first)
}

/** 硬件对话流式 chunk -> 在魔镜精灵页底部追加/更新 AI 气泡 */
export function handleHardwareMessageChunk<TMessage extends HardwareChatMessageBase>(
  host: HardwareDialogueHost<TMessage>,
  chunk: MessageChunkEvent,
): void {
  if (host._isUnloading || !host._pageVisible || host.data.type !== 'genie') return
  const sessionId = chunk.sessionId
  if (!sessionId) return
  host._hardwareSessionId = sessionId

  const turnId = String(chunk.ingressId || '').trim() || 'live'
  if (turnId !== 'live' && host._hardwareSettledIngressIds.has(turnId)) return
  const seq = Number(chunk.seq) || 0
  if (turnId !== 'live' && seq > 0) {
    const lastSeq = host._hardwareLastSeqByIngress[turnId] || 0
    if (seq <= lastSeq) return
    host._hardwareLastSeqByIngress[turnId] = seq
  }

  host._hardwareCollapseOnConfirm = false
  const incomingIngress = String(chunk.ingressId || '')
  if (
    host._hardwarePendingTurn
    && incomingIngress
    && host._hardwarePendingTurn.ingressId
    && host._hardwarePendingTurn.ingressId !== incomingIngress
  ) {
    retainHardwareLiveTurn(host)
    host._hardwareStreamText = ''
    host._hardwareUserText = ''
    host._streamingHardwareKey = ''
    host._hardwarePendingTurn = null
    host._hardwareLiveTurnId = ''
    host._hardwareLiveMessages = []
    void refreshHardwareMessagesInGenie(host, true)
  }

  const chunkText = String(chunk.text || '')
  if (!chunkText.trim() && !host._hardwareStreamText.trim()) {
    if (chunk.final && chunk.persisted !== false) host._requestRealtimeMessageSync('hardware')
    return
  }

  if (!host._hardwarePendingTurn) {
    retainHardwareLiveTurn(host)
    host._hardwareLiveTurnId = ''
  }
  beginHardwarePageConversation(host)
  host._hardwareAwaitingPersistence = true
  host._hardwareLastChunkAt = Date.now()
  host._hardwareStreamText += chunkText
  if (chunk.userText && !host._hardwareUserText) {
    host._hardwareUserText = chunk.userText
  }
  const startingTurn = !host._hardwarePendingTurn
  let pendingTurn = host._hardwarePendingTurn
  if (!pendingTurn) {
    pendingTurn = {
      sessionId,
      messageId: String(chunk.messageId || ''),
      ingressId: incomingIngress,
      userText: String(chunk.userText || ''),
      assistantText: '',
      startedAt: host._hardwareLastChunkAt,
      previousTurnId: host._hardwareSegments.find((item) => item.sessionId === sessionId)?.latestTurnId,
    }
    host._hardwarePendingTurn = pendingTurn
  }
  if (incomingIngress) pendingTurn.ingressId = incomingIngress
  pendingTurn.assistantText = host._hardwareStreamText
  if (chunk.userText) pendingTurn.userText = chunk.userText

  const parts = splitChatHistoryAiToBubbleTexts(host._hardwareStreamText)
  const prefix = `hw-turn-${turnId}`
  const startedAt = pendingTurn.startedAt
  const merged: TMessage[] = []
  host._hardwareMsgKeys = new Set<string>()
  if (host._hardwareUserText) {
    const userKey = `${prefix}-user`
    host._hardwareMsgKeys.add(userKey)
    merged.push({
      role: 'user',
      msgType: 'text',
      msgKey: userKey,
      content: host._hardwareUserText,
      sentAtMs: startedAt,
    } as TMessage)
  }
  if (parts.length === 0) {
    const key = `${prefix}-ai`
    host._streamingHardwareKey = key
    host._hardwareMsgKeys.add(key)
    merged.push({
      role: 'ai',
      msgType: 'text',
      msgKey: key,
      content: '',
      sentAtMs: startedAt + 1,
      showThinking: false,
      thinkingOpen: false,
    } as TMessage)
  } else {
    parts.forEach((part, i) => {
      const key = parts.length > 1 ? `${prefix}-ai~${i}` : `${prefix}-ai`
      if (i === parts.length - 1) host._streamingHardwareKey = key
      host._hardwareMsgKeys.add(key)
      merged.push({
        role: 'ai',
        msgType: 'text',
        msgKey: key,
        content: part,
        sentAtMs: startedAt + 1 + i,
        showThinking: false,
        thinkingOpen: false,
      } as TMessage)
    })
  }
  host._hardwareLiveMessages = merged
  host._setMessages(currentVisibleMessages(host), {
    scrollToId: host.data.fromHub ? 'msg-list-tail-anchor' : '',
  })
  if (startingTurn) void refreshHardwareMessagesInGenie(host, true)
  if (chunk.final && chunk.persisted !== false) host._requestRealtimeMessageSync('hardware')
  if (chunk.final) {
    host._hardwareStreamText = ''
    host._streamingHardwareKey = ''
    host._hardwareUserText = ''
  }
}

export function resetHardwarePeriods<TMessage extends HardwareChatMessageBase>(
  host: HardwareDialogueHost<TMessage>,
): void {
  host._hardwareSegments = []
  host._hardwareSegmentExpanded = new Set<string>()
  host._hardwareSegmentMessages = {}
  host._hardwareSegmentCursors = {}
  host._hardwareSegmentLoading = new Set<string>()
  host._hardwareSegmentsCursor = ''
  host._hardwareSegmentsMore = false
  host._hardwareLiveMessages = []
  host._hardwareLiveTurnId = ''
  host._hardwareRetainedMessages = []
  host._hardwarePageBaseline = null
  host._hardwareLiveSegmentIds = new Set<string>()
  host._hardwareShowLatestOnRefresh = false
  host._hardwareRefreshGuard.invalidate()
  host._hardwarePendingTurn = null
  host._hardwareAwaitingPersistence = false
  host._hardwareStreamText = ''
  host._hardwareUserText = ''
  host._hardwareLastChunkAt = 0
  host._hardwareSettledIngressIds = new Set<string>()
  host._hardwareLastSeqByIngress = {}
  host._hardwareCollapseOnConfirm = false
  host._hardwareAccountId = String(getStoredUserId() || '')
  host._hardwareSessionId = ''
  host._hardwareMsgKeys = new Set<string>()
}

export function adoptHardwareSegments<TMessage extends HardwareChatMessageBase>(
  host: HardwareDialogueHost<TMessage>,
  res: HardwareHistoryFetchResult<TMessage>,
  append = false,
): void {
  const incoming = res.segments || []
  const overlaps = incoming.some((item) =>
    host._hardwareSegments.some((old) => old.segmentId === item.segmentId),
  )
  const oldest = incoming[incoming.length - 1]
  const old = append
    ? host._hardwareSegments
    : res.hasMore && oldest
      ? host._hardwareSegments.filter(
        (item) =>
          Date.parse(item.startedAt) < Date.parse(oldest.startedAt)
          || (item.startedAt === oldest.startedAt && item.segmentId < oldest.segmentId),
      )
      : []
  const byId = new Map(old.map((segment) => [segment.segmentId, segment]))
  incoming.forEach((segment) => byId.set(segment.segmentId, segment))
  host._hardwareSegments = Array.from(byId.values()).sort(
    (a, b) => Date.parse(b.startedAt) - Date.parse(a.startedAt),
  )
  if (append || !overlaps || !res.hasMore) {
    host._hardwareSegmentsCursor = res.nextCursor || ''
    host._hardwareSegmentsMore = Boolean(res.hasMore)
  } else if (!res.hasMore) {
    host._hardwareSegmentsCursor = ''
    host._hardwareSegmentsMore = false
  }
  host.setData({ hardwareSegmentsMore: host._hardwareSegmentsMore })
}

export function beginHardwarePageConversation<TMessage extends HardwareChatMessageBase>(
  host: HardwareDialogueHost<TMessage>,
): void {
  if (!host._hardwarePageBaseline) {
    host._hardwarePageBaseline = new Map(
      host._hardwareSegments.map((segment) => [segment.segmentId, { ...segment }]),
    )
  }
}

export function retainHardwareLiveTurn<TMessage extends HardwareChatMessageBase>(
  host: HardwareDialogueHost<TMessage>,
): void {
  const byKey = new Map(host._hardwareRetainedMessages.map((message) => [message.msgKey, message]))
  host._hardwareLiveMessages.forEach((message) => byKey.set(message.msgKey, message))
  host._hardwareRetainedMessages = Array.from(byKey.values())
  host._hardwareLiveMessages = []
}

export function hardwareHistoryViewForHost<TMessage extends HardwareChatMessageBase>(
  host: HardwareDialogueHost<TMessage>,
  segment: HardwareDialogueSegment,
) {
  if (host._hardwareLiveSegmentIds.has(segment.segmentId)) {
    const baseline = host._hardwarePageBaseline?.get(segment.segmentId)
    return baseline
      ? hardwareSegmentHistoryView(baseline)
      : { ...hardwareSegmentHistoryView(segment), messageCount: 0, roundCount: 0 }
  }
  return hardwareSegmentHistoryView(segment, host._hardwareLiveTurnId)
}

export function hardwareHistoryDayMessages<TMessage extends HardwareChatMessageBase>(
  host: HardwareDialogueHost<TMessage>,
): Array<{ sentAtMs: number }> {
  return host._hardwareSegments
    .map((segment) => hardwareHistoryViewForHost(host, segment))
    .filter((view) => view.messageCount > 0)
    .map((view) => ({ sentAtMs: Date.parse(view.startedAt) || 0 }))
}

export function composeHardwareMessages<TMessage extends HardwareChatMessageBase>(
  host: HardwareDialogueHost<TMessage>,
  appMessages: TMessage[],
): TMessage[] {
  const rows = (stripTimeMessages(appMessages as never[]) as unknown as TMessage[]).filter(
    (item) => !isHardwarePresentationMessage(item),
  )
  const historyStartMs = host.data.fromHub
    ? host._hubViewingHistory
      ? host._hubHistoryStartMs
      : Infinity
    : 0
  for (const segment of host._hardwareSegments) {
    const view = hardwareHistoryViewForHost(host, segment)
    if (!view.messageCount || (Date.parse(view.startedAt) || 0) < historyStartMs) continue
    const expanded = host._hardwareSegmentExpanded.has(segment.segmentId)
    let preview = host._stripFirstTokenContextPrefix(String(view.preview || '').trim())
    const parts = splitChatHistoryAiToBubbleTexts(preview)
    preview = String(parts[parts.length - 1] || preview).trim()
    rows.push({
      role: 'hub_turn',
      msgKey: `${HARDWARE_SEGMENT_KEY_PREFIX}${segment.segmentId}`,
      sentAtMs: Date.parse(view.startedAt) || 0,
      content: preview,
      hardwareSegment: {
        segmentId: segment.segmentId,
        title: '硬件对话',
        preview: preview.slice(0, 120),
        timeLabel: formatHardwareSegmentTime(view.startedAt, view.endedAt, true),
        roundLabel: view.roundCount ? `${view.roundCount}轮对话` : '对话记录',
        expanded,
        loading: host._hardwareSegmentLoading.has(segment.segmentId),
        more: Boolean(host._hardwareSegmentCursors[segment.segmentId]),
      },
    } as TMessage)
    if (expanded) {
      const history = (host._hardwareSegmentMessages[segment.segmentId] || [])
        .filter((message) => !host._hardwareLiveTurnId || message.turnId !== host._hardwareLiveTurnId)
        .filter(
          (message) =>
            !host._hardwareLiveSegmentIds.has(segment.segmentId)
            || host._parseSendTimeMs(message.sendTime) <= Date.parse(view.endedAt),
        )
      rows.push(...host._mapHistoryVosToMessages(history))
    }
  }
  rows.push(...host._hardwareRetainedMessages, ...host._hardwareLiveMessages)
  return host._sortConversationByTime(rows)
}

export async function toggleHardwareSegment<TMessage extends HardwareChatMessageBase>(
  host: HardwareDialogueHost<TMessage>,
  e: { currentTarget: { dataset: { segmentId: string } } },
): Promise<void> {
  const id = String(e.currentTarget.dataset.segmentId || '')
  if (!id) return
  if (host._hardwareSegmentExpanded.has(id)) {
    host._hardwareSegmentExpanded.delete(id)
    host._setMessages(currentVisibleMessages(host))
    return
  }
  host._hardwareSegmentExpanded.add(id)
  host._setMessages(currentVisibleMessages(host))
  await loadHardwareSegment(host, id, true)
}

export async function loadMoreInHardwareSegment<TMessage extends HardwareChatMessageBase>(
  host: HardwareDialogueHost<TMessage>,
  e: { currentTarget: { dataset: { segmentId: string } } },
): Promise<void> {
  await loadHardwareSegment(host, String(e.currentTarget.dataset.segmentId || ''))
}

export async function loadHardwareSegment<TMessage extends HardwareChatMessageBase>(
  host: HardwareDialogueHost<TMessage>,
  id: string,
  refresh = false,
): Promise<void> {
  const segment = host._hardwareSegments.find((item) => item.segmentId === id)
  if (!segment || host._hardwareSegmentLoading.has(id)) return
  const accountId = String(getStoredUserId() || '')
  const liveId = host._hardwareLiveTurnId
  const loadingSet = host._hardwareSegmentLoading
  const expandedSet = host._hardwareSegmentExpanded
  loadingSet.add(id)
  host._setMessages(currentVisibleMessages(host))
  try {
    const targetCount = refresh ? Math.max(100, host._hardwareSegmentMessages[id]?.length || 0) : 0
    let cursor = refresh ? '' : host._hardwareSegmentCursors[id] || ''
    let accumulated = refresh
      ? ([] as ChatMessageVO[])
      : (host._hardwareSegmentMessages[id] || []).slice()
    do {
      const res = await ChatApi.getHardwareSegmentMessages({
        sessionId: segment.sessionId,
        segmentId: id,
        after: cursor || undefined,
        excludeTurnId: liveId || undefined,
        pageSize: 100,
      })
      if (res.code !== 0 || !res.data) throw new Error('HARDWARE_SEGMENT_UNAVAILABLE')
      if (
        host._isUnloading
        || !host._pageVisible
        || accountId !== String(getStoredUserId() || '')
        || loadingSet !== host._hardwareSegmentLoading
        || expandedSet !== host._hardwareSegmentExpanded
        || liveId !== host._hardwareLiveTurnId
      ) {
        return
      }
      const byId = new Map(accumulated.map((message) => [message.messageId, message]))
      res.data.messages.forEach((message) => byId.set(message.messageId, message))
      accumulated = Array.from(byId.values())
      const next = res.data.hasMore ? res.data.nextCursor : ''
      if (next && next === cursor) throw new Error('HARDWARE_CURSOR_STALLED')
      cursor = next
    } while (refresh && cursor && accumulated.length < targetCount)
    host._hardwareSegmentMessages[id] = accumulated
    host._hardwareSegmentCursors[id] = cursor
  } catch {
    if (host._pageVisible && accountId === String(getStoredUserId() || '')) {
      wx.showToast({ title: '对话加载失败，请点击重试', icon: 'none' })
    }
    if (!host._hardwareSegmentMessages[id]?.length) host._hardwareSegmentExpanded.delete(id)
  } finally {
    loadingSet.delete(id)
    if (!host._isUnloading && host._pageVisible && accountId === String(getStoredUserId() || '')) {
      host._setMessages(currentVisibleMessages(host))
      if (liveId !== host._hardwareLiveTurnId && host._hardwareSegmentExpanded.has(id)) {
        void loadHardwareSegment(host, id, true)
      }
    }
  }
}

export async function fetchHardwareSegmentsPage<TMessage extends HardwareChatMessageBase>(
  host: HardwareDialogueHost<TMessage>,
): Promise<boolean> {
  const cursor = host._hardwareSegmentsCursor
  if (!cursor) return false
  const accountId = String(getStoredUserId() || '')
  const requestId = host._hubHistoryRequestId
  const res = await ChatApi.listHardwareSegments({ before: cursor, pageSize: 20 })
  if (
    host._isUnloading
    || !host._pageVisible
    || accountId !== String(getStoredUserId() || '')
    || requestId !== host._hubHistoryRequestId
    || cursor !== host._hardwareSegmentsCursor
  ) {
    return false
  }
  if (res.code !== 0 || !res.data) throw new Error('HARDWARE_SEGMENTS_UNAVAILABLE')
  if (
    res.data.hasMore
    && (!res.data.segments.length || !res.data.nextCursor || res.data.nextCursor === cursor)
  ) {
    throw new Error('HARDWARE_CURSOR_STALLED')
  }
  adoptHardwareSegments(
    host,
    {
      ok: true,
      sessionFound: true,
      sessionId: '',
      messages: [],
      msgKeys: new Set<string>(),
      segments: res.data.segments,
      nextCursor: res.data.nextCursor,
      hasMore: res.data.hasMore,
    },
    true,
  )
  return true
}

export async function loadMoreHardwareSegments<TMessage extends HardwareChatMessageBase>(
  host: HardwareDialogueHost<TMessage>,
): Promise<void> {
  if (host.data.fromHub) {
    await host._revealHubHistoryDay()
    return
  }
  if (host._hardwareSegmentsLoadMore || !host._hardwareSegmentsCursor) return
  host._hardwareSegmentsLoadMore = true
  host.setData({ hardwareSegmentsLoading: true })
  try {
    if (!(await fetchHardwareSegmentsPage(host))) return
    host._setMessages(currentVisibleMessages(host))
  } catch {
    wx.showToast({ title: '历史加载失败，请重试', icon: 'none' })
  } finally {
    host._hardwareSegmentsLoadMore = false
    if (!host._isUnloading) host.setData({ hardwareSegmentsLoading: false })
  }
}

export async function fetchHardwareDialogueHistory<TMessage extends HardwareChatMessageBase>(
  host: HardwareDialogueHost<TMessage>,
): Promise<HardwareHistoryFetchResult<TMessage>> {
  const res = await ChatApi.listHardwareSegments({
    pageSize: 20,
    currentSessionId: host._hardwareSessionId || undefined,
  })
  if (res.code !== 0 || !res.data) throw new Error('HARDWARE_HISTORY_UNAVAILABLE')
  return {
    ok: true,
    sessionFound: res.data.segments.length > 0,
    sessionId: host._hardwareSessionId,
    messages: [],
    msgKeys: new Set<string>(),
    segments: res.data.segments,
    currentTurn: res.data.currentTurn,
    nextCursor: res.data.nextCursor,
    hasMore: res.data.hasMore,
    serverNow: res.data.serverNow,
  }
}

export async function refreshHardwareMessagesInGenie<TMessage extends HardwareChatMessageBase>(
  host: HardwareDialogueHost<TMessage>,
  force = false,
): Promise<void> {
  if (host._isUnloading || !host._pageVisible || host.data.type !== 'genie' || !getAccessToken()) return
  if (!force && !host._hardwarePendingTurn && !host._hardwareLiveTurnId) return
  if (host._historyLoadInFlight) {
    host._hardwareRefreshQueued = true
    return
  }
  const accountId = String(getStoredUserId() || '')
  if (host._hardwareAccountId !== accountId) resetHardwarePeriods(host)
  const requestId = host._hardwareRefreshGuard.begin()
  const pending = host._hardwarePendingTurn
  const sessionId = host._hardwareSessionId
  try {
    const res = await fetchHardwareDialogueHistory(host)
    if (
      host._isUnloading
      || !host._pageVisible
      || accountId !== String(getStoredUserId() || '')
      || !host._hardwareRefreshGuard.isLatest(requestId)
      || pending !== host._hardwarePendingTurn
      || sessionId !== host._hardwareSessionId
    ) {
      return
    }
    const knownTurnId =
      host._hardwareSegments.find((item) => item.sessionId.split(':')[1] === sessionId.split(':')[1])
        ?.latestTurnId || ''
    const current = host._mapHistoryVosToMessages(res.currentTurn || [])
    const currentId = res.currentTurn?.[0]?.turnId || ''
    const matched = pending
      ? currentId !== pending.previousTurnId && historyContainsPendingTurn(current, pending)
      : true
    const requestedLive = Boolean(
      pending
        || host._hardwareLiveTurnId
        || (host._hardwareShowLatestOnRefresh && currentId && currentId !== knownTurnId),
    )
    if (
      requestedLive
      && !host._hardwareCollapseOnConfirm
      && currentId
      && (!pending || currentId !== pending.previousTurnId)
    ) {
      beginHardwarePageConversation(host)
      for (const segment of res.segments || []) {
        if (segment.latestTurnId === currentId) host._hardwareLiveSegmentIds.add(segment.segmentId)
      }
    }
    adoptHardwareSegments(host, res)
    if (!pending && currentId === knownTurnId) host._hardwareShowLatestOnRefresh = false
    if (matched && requestedLive && current.length) {
      if (!pending && host._hardwareLiveTurnId && host._hardwareLiveTurnId !== currentId) {
        retainHardwareLiveTurn(host)
      }
      host._hardwareLiveMessages = host._hardwareCollapseOnConfirm ? [] : current
      host._hardwareLiveTurnId = host._hardwareCollapseOnConfirm ? '' : currentId
      host._hardwareCollapseOnConfirm = false
      markHardwareIngressSettled(host, pending?.ingressId || '')
      host._hardwareAwaitingPersistence = false
      host._hardwarePendingTurn = null
      host._hardwareStreamText = ''
      host._streamingHardwareKey = ''
      host._hardwareUserText = ''
      host._hardwareShowLatestOnRefresh = false
    }
    host._setMessages(currentVisibleMessages(host), {
      scrollToId: pending && matched && host.data.fromHub ? 'msg-list-tail-anchor' : '',
    })
    for (const id of host._hardwareSegmentExpanded) void loadHardwareSegment(host, id, true)
  } catch (error) {
    console.error('[chat-detail] hardware periods refresh failed', error)
  }
}

export function collapseHardwareForAppHide<TMessage extends HardwareChatMessageBase>(
  host: HardwareDialogueHost<TMessage>,
): void {
  if (host._isUnloading || host.data.type !== 'genie') return
  host._pageVisible = false
  host._hardwareRefreshGuard.invalidate()
  host._hardwareSegmentExpanded.clear()
  host._hardwareSegmentMessages = {}
  host._hardwareCollapseOnConfirm = Boolean(host._hardwarePendingTurn)
  host._hardwareLiveTurnId = ''
  host._hardwareRetainedMessages = []
  host._hardwarePageBaseline = null
  host._hardwareLiveSegmentIds.clear()
  host._hardwareLiveMessages = []
  host._hardwareShowLatestOnRefresh = false
  if (host.data.fromHub) {
    ++host._hubHistoryRequestId
    host._hubViewingHistory = false
    host._hubHistoryStartMs = 0
    host._hubHistoryEndMs = Infinity
    host._hubWindowStartKey = ''
    host._hubHistoryGestureReady = false
    host._hubHasLeftListTop = false
    host._hubHistoryRevealBlockedUntil = Date.now() + 800
    host._hubEntryBoundaryMs = Date.now()
    host._hubPreambleDismissed = false
    host._hubNeedsRebootstrap = true
    host.setData({
      hubEntryState: 'daily',
      hubPreamble: null,
      hubPreambleExpanded: false,
      hubHardwareHandoff: null,
      hubHardwareHandoffExpanded: false,
      scrollToId: '',
    })
  }
  host._setMessages(currentVisibleMessages(host))
}
