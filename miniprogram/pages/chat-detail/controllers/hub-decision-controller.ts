import {
  decisionConfirmIdempotencyKey,
  markDecisionOptionSelected,
  type HubFunctionCardView,
} from '../../../utils/hub-function-card'
import { type ChatMessage } from '../session-helpers'

export interface HubDecisionHost {
  _hubDecisionSubmitting: boolean
  _liveDecisionCardTimes?: Record<string, number>
  data: {
    messages: ChatMessage[]
    genieSending?: boolean
    genieChatNeedLogin?: boolean
    pendingImages?: string[]
  }
  computeInputCanSend: (val: string, pending?: string[]) => boolean
  _hubWorkingMessages: () => ChatMessage[]
  _setMessages: (messages: ChatMessage[], extra?: Record<string, unknown>, cb?: () => void) => void
  _rememberServerHubCard: (view: HubFunctionCardView) => void
  _scheduleMessageListViewportSync: (delayMs?: number) => void
  sendGenieTextMessage: (
    text: string,
    opts?: { cardId?: string; optionId?: string; idempotencyKey?: string },
  ) => Promise<void>
  dismissFeatureGuide: () => void
  setData: (patch: Record<string, unknown>, cb?: () => void) => void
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
