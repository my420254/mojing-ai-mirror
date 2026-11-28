import {
  decisionConfirmIdempotencyKey,
  markDecisionOptionSelected,
  type HubFunctionCardView,
} from '../../../utils/hub-function-card'
import { type ChatMessage } from '../session-helpers'

export interface PendingDecisionBanner {
  count: number
  cardId: string
  msgKey: string
  title: string
}

export interface HubDecisionHost {
  _hubDecisionSubmitting: boolean
  _liveDecisionCardTimes?: Record<string, number>
  _dismissedPendingDecisionCardIds?: Set<string>
  data: {
    fromHub?: boolean
    messages: ChatMessage[]
    genieSending?: boolean
    genieChatNeedLogin?: boolean
    pendingImages?: string[]
    pendingDecisionBanner?: PendingDecisionBanner | null
    scrollToId?: string
  }
  computeInputCanSend: (val: string, pending?: string[]) => boolean
  _hubWorkingMessages: () => ChatMessage[]
  _setMessages: (messages: ChatMessage[], extra?: Record<string, unknown>, cb?: () => void) => void
  _rememberServerHubCard: (view: HubFunctionCardView) => void
  _scheduleMessageListViewportSync: (delayMs?: number) => void
  _revealHubHistoryDay?: (target?: string, requestedDay?: number) => Promise<void>
  sendGenieTextMessage: (
    text: string,
    opts?: { cardId?: string; optionId?: string; idempotencyKey?: string },
  ) => Promise<void>
  dismissFeatureGuide: () => void
  setData: (patch: Record<string, unknown>, cb?: () => void) => void
}

function isPendingDecisionMessage(item?: ChatMessage | null): boolean {
  const card = item?.hubFunctionCard
  if (!card || card.cardKind !== 'decision') return false
  if (card.decisionStatus === 'done') return false
  if (String(card.selectedOptionId || '').trim()) return false
  return Boolean(String(card.cardId || '').trim())
}

export function derivePendingDecisionBanner(
  workingMessages: ChatMessage[],
  visibleMessages: ChatMessage[],
  dismissedCardIds?: ReadonlySet<string> | null,
): PendingDecisionBanner | null {
  const pendingList = (workingMessages || []).filter((item) => {
    if (!isPendingDecisionMessage(item)) return false
    const cid = String(item.hubFunctionCard?.cardId || '').trim()
    return !dismissedCardIds?.has(cid)
  })
  if (!pendingList.length) return null

  const latest = pendingList[pendingList.length - 1]
  const cardId = String(latest.hubFunctionCard?.cardId || '').trim()
  const msgKey = String(latest.msgKey || '').trim()
  const title = String(latest.hubFunctionCard?.title || '').trim() || '待确认操作'

  const nonTimeVisible = (visibleMessages || []).filter((item) => item.role !== 'time')
  let visibleIdx = -1
  for (let i = nonTimeVisible.length - 1; i >= 0; i -= 1) {
    const candidate = nonTimeVisible[i]
    if (
      (msgKey && candidate.msgKey === msgKey)
      || (cardId && candidate.hubFunctionCard?.cardId === cardId)
    ) {
      visibleIdx = i
      break
    }
  }

  // 当未决卡片就在视口底部最近 2 条消息内（刚弹出尚未被后续对话顶走）时，不重复展示胶囊条
  if (visibleIdx >= 0 && nonTimeVisible.length - 1 - visibleIdx < 2) {
    return null
  }

  return {
    count: pendingList.length,
    cardId,
    msgKey,
    title,
  }
}

export async function locatePendingDecisionCard(host: HubDecisionHost): Promise<void> {
  const banner = host.data.pendingDecisionBanner
  if (!banner) return
  const targetMsgKey = String(banner.msgKey || '').trim()
  const targetCardId = String(banner.cardId || '').trim()
  const visible = (host.data.messages || []) as ChatMessage[]
  const scrollIndex = visible.findIndex(
    (item) =>
      (targetMsgKey && item.msgKey === targetMsgKey)
      || (targetCardId && item.hubFunctionCard?.cardId === targetCardId),
  )
  if (scrollIndex >= 0) {
    host.setData({ scrollToId: '' }, () => {
      host.setData({ scrollToId: `msg-${scrollIndex}` })
    })
    return
  }
  if (host.data.fromHub && typeof host._revealHubHistoryDay === 'function' && targetMsgKey) {
    await host._revealHubHistoryDay(targetMsgKey)
  }
}

export function dismissPendingDecisionBanner(host: HubDecisionHost, cardId?: string): void {
  const targetCardId = String(cardId || host.data.pendingDecisionBanner?.cardId || '').trim()
  if (!targetCardId) return
  if (!host._dismissedPendingDecisionCardIds) {
    host._dismissedPendingDecisionCardIds = new Set<string>()
  }
  host._dismissedPendingDecisionCardIds.add(targetCardId)
  const working = host.data.fromHub ? host._hubWorkingMessages() : (host.data.messages || [])
  const nextBanner = derivePendingDecisionBanner(
    working,
    host.data.messages || [],
    host._dismissedPendingDecisionCardIds,
  )
  host.setData({ pendingDecisionBanner: nextBanner }, () => {
    host._scheduleMessageListViewportSync(0)
  })
}

export async function handleHubDecisionOptionTap(
  host: HubDecisionHost,
  e: { currentTarget?: { dataset?: { cardId?: string; optionId?: string; text?: string } } },
): Promise<void> {
  const cardId = String(e.currentTarget?.dataset?.cardId || '').trim()
  const optionId = String(e.currentTarget?.dataset?.optionId || '').trim()
  const text = String(e.currentTarget?.dataset?.text || '').trim()
  if (!text || host._hubDecisionSubmitting || host.data.genieSending || host.data.genieChatNeedLogin) return
  const messages = (host.data.messages || []) as ChatMessage[]
  const decisionHost = messages.find(
    (item) => item.hubFunctionCard?.cardId === cardId && item.hubFunctionCard?.cardKind === 'decision',
  )
  const card = decisionHost?.hubFunctionCard
  if (card?.decisionStatus === 'done') return
  // 决策卡必须带完整的服务端身份；缺 cardId/optionId 不得降级成普通文本。
  if (!cardId || !optionId || !card || !card.options.some((option) => option.optionId === optionId)) {
    if (typeof wx !== 'undefined') {
      wx.showToast({ title: '这张决策卡已失效，请重新加载', icon: 'none' })
    }
    return
  }
  host.setData(
    {
      inputValue: text,
      inputCanSend: host.computeInputCanSend(text, host.data.pendingImages),
    },
    () => {
      host._scheduleMessageListViewportSync(0)
    },
  )
  host._hubDecisionSubmitting = true
  try {
    await host.sendGenieTextMessage(
      text,
      cardId && optionId
        ? { cardId, optionId, idempotencyKey: decisionConfirmIdempotencyKey(cardId, optionId) }
        : undefined,
    )
  } finally {
    host._hubDecisionSubmitting = false
  }
}

export function confirmHubDecisionAfterResponse(
  host: HubDecisionHost,
  cardId?: string,
  optionId?: string,
): void {
  if (!cardId || !optionId) return
  const messages = host._hubWorkingMessages()
  const decisionHost = messages.find((item) => item.hubFunctionCard?.cardId === cardId)
  const card = decisionHost?.hubFunctionCard
  if (!card || card.cardKind !== 'decision' || card.decisionStatus === 'done') return
  if (!card.options.some((option) => option.optionId === optionId)) return
  const confirmed = markDecisionOptionSelected(card, optionId)
  host._rememberServerHubCard(confirmed)
  if (host._dismissedPendingDecisionCardIds) {
    host._dismissedPendingDecisionCardIds.delete(cardId)
  }
  if (host._liveDecisionCardTimes && decisionHost?.msgKey) {
    delete host._liveDecisionCardTimes[decisionHost.msgKey]
  }
  host._setMessages(messages.filter((item) => item.msgKey !== decisionHost?.msgKey))
}

export function handleGuideTryPrompt(
  host: Pick<HubDecisionHost, 'dismissFeatureGuide' | 'setData' | 'sendGenieTextMessage'>,
  e: { currentTarget?: { dataset?: { prompt?: string } } },
): void {
  const prompt = String(e.currentTarget?.dataset?.prompt || '').trim()
  host.dismissFeatureGuide()
  if (!prompt) return
  host.setData({ inputValue: '', inputCanSend: false })
  void host.sendGenieTextMessage(prompt)
}
