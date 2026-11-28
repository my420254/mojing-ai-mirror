import { ChatApi } from '../../../api/chat'
import { historyDayStart, previousHistoryDay } from '../../../utils/hub-history-window'
import { stripTimeMessages } from '../../../utils/hub-turn-state'
import { isLikelyNetworkFailure, toastNetworkUnavailable } from '../../../utils/request'
import { getStoredUserId } from '../../../utils/user-info'
import {
  applyFirstAiWelcomeNickname,
  enrichAiBubbleFlags,
  mapHistoryVosToMessages,
  sortConversationByTime,
  withTimeDividers,
  type ChatMessage,
} from '../session-helpers'

export interface HubHistoryHost {
  _isUnloading: boolean
  _loadingMoreLock: boolean
  _allowHistoryPullMore: boolean
  _hubHistoryRevealBlockedUntil: number
  _hubHistoryGestureReady: boolean
  _hubHistoryRequestId: number
  _historySessionId: string
  _hubAppHistoryOldestMs: number
  _hubHistoryTotal: number
  _hubViewingHistory: boolean
  _hubHistoryStartMs: number
  _hubHistoryEndMs: number
  _hubFullTimeline: ChatMessage[]
  _hardwareMsgKeys: Set<string>
  _hardwareSegments: Array<{ startedAt: string }>
  _hardwareSegmentsMore: boolean
  _hubMirrorHistory: { sessionId: string; page: number; more: boolean; oldest: number } | null
  data: {
    type?: string
    fromHub?: boolean
    historyLoading?: boolean
    historyPageNo: number
    hasMoreHistory?: boolean
    messages: ChatMessage[]
  }
  setData: (patch: Record<string, unknown>, cb?: () => void) => void
  _hubWorkingMessages: () => ChatMessage[]
  _hardwareHistoryDayMessages: () => Array<{ sentAtMs?: number }>
  _withHubResultMessages: (messages: ChatMessage[]) => ChatMessage[]
  _fetchHardwareSegmentsPage: () => Promise<boolean>
  _publishHubMessages: (full: ChatMessage[], extra?: Record<string, unknown>, cb?: () => void) => void
  _setMessages: (messages: ChatMessage[], extra?: Record<string, unknown>, cb?: () => void) => void
  _scheduleMessageListViewportSync: (delayMs?: number) => void
}

export async function fetchHubHistoryPage(host: HubHistoryHost, mirror = false): Promise<boolean> {
  const requestId = host._hubHistoryRequestId
  const accountId = getStoredUserId()
  const source = mirror ? host._hubMirrorHistory : null
  const sessionId = source?.sessionId || host._historySessionId
  if (!sessionId) throw new Error('HISTORY_SESSION_MISSING')
  const page = (source?.page ?? host.data.historyPageNo) + 1
  const res = await ChatApi.getHistory(
    { sessionId, pageNo: page, pageSize: 40 },
    { showLoading: false, showError: false, auth: true },
  )
  if (res.code !== 0) throw new Error('HISTORY_UNAVAILABLE')
  if (accountId !== getStoredUserId()) {
    ++host._hubHistoryRequestId
    return false
  }
  if (host._isUnloading || requestId !== host._hubHistoryRequestId) return false
  const list = res.data?.list || []
  const raw = mapHistoryVosToMessages([...list].reverse())
  const total = res.data?.total || 0
  if (source) {
    raw.forEach((item) => {
      if (item.msgKey) host._hardwareMsgKeys.add(item.msgKey)
    })
    source.page = page
    source.more = list.length > 0 && page * 40 < total
    source.oldest = Math.min(source.oldest, ...raw.map((item) => item.sentAtMs || Infinity))
  } else {
    host._hubAppHistoryOldestMs = Math.min(
      host._hubAppHistoryOldestMs,
      ...raw.map((item) => item.sentAtMs || Infinity),
    )
    host._hubHistoryTotal = list.length ? total : 0
    host.setData({ historyPageNo: page })
  }
  const existing = new Set(host._hubWorkingMessages().map((item) => item.msgKey))
  host._hubFullTimeline = stripTimeMessages(
    host._withHubResultMessages(
      sortConversationByTime([
        ...raw.filter((item) => !existing.has(item.msgKey)),
        ...host._hubWorkingMessages(),
      ]),
    ),
  )
  return list.length > 0
}

export async function revealHubHistoryDay(
  host: HubHistoryHost,
  target = '',
  requestedDay = 0,
): Promise<void> {
  if (host._loadingMoreLock || host.data.historyLoading) return
  host._loadingMoreLock = true
  const previousKeys = stripTimeMessages(host.data.messages as ChatMessage[])
    .map((item) => item.msgKey)
    .filter(Boolean)
  const requestId = ++host._hubHistoryRequestId
  host.setData({ loadingMoreHistory: true })
  try {
    const hasAppMore = () => host.data.historyPageNo * 40 < host._hubHistoryTotal
    let day = requestedDay
    const before = host._hubViewingHistory ? host._hubHistoryStartMs : Infinity
    while (!host._isUnloading && requestId === host._hubHistoryRequestId) {
      const full = host._hubWorkingMessages()
      const found = target ? full.find((item) => item.msgKey === target) : null
      day =
        requestedDay
        || (target
          ? historyDayStart(found?.sentAtMs)
          : previousHistoryDay([...full, ...host._hardwareHistoryDayMessages()], before))
      const oldest = host._hubAppHistoryOldestMs
      if (hasAppMore() && (!day || oldest >= day)) {
        await fetchHubHistoryPage(host)
        continue
      }
      const hardwareOldest = Math.min(
        ...host._hardwareSegments
          .map((segment) => Date.parse(segment.startedAt))
          .filter((ms) => Number.isFinite(ms) && ms > 0),
      )
      if (host._hardwareSegmentsMore && (!day || hardwareOldest >= day)) {
        if (!(await host._fetchHardwareSegmentsPage())) return
        continue
      }
      const mirror = host._hubMirrorHistory
      if (mirror?.more && (!day || mirror.oldest >= day)) {
        await fetchHubHistoryPage(host, true)
        continue
      }
      break
    }
    if (host._isUnloading || requestId !== host._hubHistoryRequestId) return
    if (!day) {
      if (target && typeof wx !== 'undefined') {
        wx.showToast({ title: '未找到对应历史对话', icon: 'none' })
      }
      return
    }
    host._hubViewingHistory = true
    host._hubHistoryStartMs = day
    host._hubHistoryEndMs = Infinity
    host._publishHubMessages(host._hubWorkingMessages(), { scrollToId: '' }, () => {
      const visible = host.data.messages as ChatMessage[]
      let scrollIndex = -1
      if (target) {
        scrollIndex = Math.max(0, visible.findIndex((item) => item.msgKey === target))
      } else if (requestedDay) {
        const hardwareKey = visible.find((item) => host._hardwareMsgKeys.has(item.msgKey || ''))?.msgKey
        scrollIndex = Math.max(0, visible.findIndex((item) => item.msgKey === hardwareKey))
      } else {
        for (const key of previousKeys) {
          scrollIndex = visible.findIndex((item) => item.msgKey === key)
          if (scrollIndex >= 0) break
        }
      }
      if (scrollIndex >= 0) host.setData({ scrollToId: `msg-${scrollIndex}` })
    })
  } catch {
    if (requestId === host._hubHistoryRequestId && !host._isUnloading && typeof wx !== 'undefined') {
      wx.showToast({ title: '历史加载失败，请重试', icon: 'none' })
    }
  } finally {
    host._loadingMoreLock = false
    host._hubHistoryRevealBlockedUntil = Date.now() + 800
    host.setData({ loadingMoreHistory: false })
  }
}

export async function handleScrollToUpper(host: HubHistoryHost): Promise<void> {
  if (host.data.type !== 'genie') return
  if (host.data.historyLoading || !host._allowHistoryPullMore) return
  if (host.data.fromHub) {
    if (Date.now() < host._hubHistoryRevealBlockedUntil) return
    host._hubHistoryGestureReady = false
    await revealHubHistoryDay(host)
    return
  }
  if (!host.data.hasMoreHistory) return
  if (host._loadingMoreLock) return
  const sessionId = host._historySessionId
  if (!sessionId) return

  host._loadingMoreLock = true
  const nextPage = host.data.historyPageNo + 1
  host.setData({ loadingMoreHistory: true })

  try {
    const histRes = await ChatApi.getHistory(
      { sessionId, pageNo: nextPage, pageSize: 40 },
      { showLoading: false, showError: false, auth: true },
    )

    if (histRes.code !== 0) {
      host.setData({ loadingMoreHistory: false, hasMoreHistory: true })
      return
    }
    if (!histRes.data?.list?.length) {
      host.setData({ hasMoreHistory: false, loadingMoreHistory: false })
      return
    }

    const list = histRes.data.list
    const total = histRes.data?.total ?? 0
    const chronological = [...list].reverse()
    const rawMessages = applyFirstAiWelcomeNickname(mapHistoryVosToMessages(chronological))
    const currentMessages = host.data.fromHub
      ? host._hubWorkingMessages()
      : (host.data.messages as ChatMessage[])
    const merged = host.data.fromHub
      ? host._withHubResultMessages([...rawMessages, ...currentMessages])
      : [...withTimeDividers(enrichAiBubbleFlags(rawMessages, { genieSending: false })), ...currentMessages]

    const hasMore = nextPage * 40 < total
    host._hubHistoryTotal = total
    if (host.data.fromHub) {
      host._hubViewingHistory = true
      host._setMessages(
        merged,
        {
          historyPageNo: nextPage,
          hasMoreHistory: hasMore,
          loadingMoreHistory: false,
          scrollToId: currentMessages.length ? `msg-${rawMessages.length}` : '',
        },
        () => {
          host._scheduleMessageListViewportSync(0)
        },
      )
    } else {
      host.setData(
        {
          messages: merged,
          historyPageNo: nextPage,
          hasMoreHistory: hasMore,
          loadingMoreHistory: false,
          scrollToId: currentMessages.length ? `msg-${rawMessages.length}` : '',
        },
        () => {
          host._scheduleMessageListViewportSync(0)
        },
      )
    }
  } catch (e) {
    console.error('[chat-detail] onScrollToUpper 异常', e)
    host.setData({ loadingMoreHistory: false, hasMoreHistory: true })
    if (isLikelyNetworkFailure(e)) toastNetworkUnavailable()
  } finally {
    host._loadingMoreLock = false
  }
}
