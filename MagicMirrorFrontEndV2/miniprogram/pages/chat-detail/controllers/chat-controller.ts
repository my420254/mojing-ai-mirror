import { ChatApi, maybeWarmWeatherLocationForInput } from '../../../api/chat'
import { DeepReportChatApi } from '../../../api/deep-report'
import { USE_LOCAL_PRIVATE_MODE } from '../../../config/api'
import {
  createAiProtocolStream,
  type AiProtocolStreamHandle,
  type AiProtocolStreamMessage,
} from '../../../utils/ai-protocol-stream'
import { mapDeepReportChatHistory } from '../../../utils/deep-report-chat-presentation'
import { mapServerFunctionCard } from '../../../utils/hub-function-card'
import { getAccessToken, isLikelyNetworkFailure } from '../../../utils/request'
import { sseDiag } from '../../../utils/sse-diagnostics'
import {
  accountStorageKey,
  enrichAiBubbleFlags,
  ensureAiMessageAfterUser,
  isDeepReportGenerationIntent,
  isSkinDiaryGenerationIntent,
  isSkinDiaryProgressSubmission,
  isVisibleAiStreamContent,
  mapPatchUserByKey,
  nextLocalAiMsgKey,
  resetAiReplyPlaceholder,
  withQuickJumpOnAiMessage,
  withTimeDividers,
  writeGenieMessagesCache,
  type ChatMessage,
  type GenerationProgressCard,
} from '../session-helpers'
import { MOJING_CHAT_SESSION_STORAGE_KEY } from './incremental-refresh-controller'

export interface ChatControllerHost {
  _isUnloading: boolean
  _genieLastSendAt: number
  _manualStopSending: boolean
  _historySessionId: string
  _hubFullTimeline: ChatMessage[]
  _hubWindowStartKey: string
  _hubViewingHistory: boolean
  _hubHasLeftListTop: boolean
  _hubHistoryRevealBlockedUntil: number
  _liveDecisionCardTimes: Record<string, number>
  _activeSseTask: WechatMiniprogram.RequestTask | null
  _activeAiStream: AiProtocolStreamHandle | null
  data: {
    type?: string
    fromHub?: boolean
    reportId?: string
    messages: ChatMessage[]
    inputValue: string
    pendingImages: string[]
    pendingPhotoPath?: string
    genieSending?: boolean
    genieChatNeedLogin?: boolean
    reportSending?: boolean
  }
  setData: (patch: Record<string, unknown>, cb?: () => void) => void
  collapsePreparation: () => void
  _ensureOnlineForHubAction: () => Promise<boolean>
  _dismissHubPreamble: (force?: boolean) => void
  _hubWorkingMessages: () => ChatMessage[]
  _setMessages: (messages: ChatMessage[], extra?: Record<string, unknown>, cb?: () => void) => void
  _publishHubMessages: (full: ChatMessage[], extra?: Record<string, unknown>, cb?: () => void) => void
  _applyProgressUi: (
    cards: GenerationProgressCard[],
    baseMessages?: ChatMessage[],
    extra?: Record<string, unknown>,
    cb?: () => void,
  ) => void
  _msgListHeightsDataForInputStrip: (hasStrip: boolean, includeProgressStrip?: boolean) => Record<string, unknown>
  _withServerHubCards: (messages: ChatMessage[]) => ChatMessage[]
  _applyServerFunctionCard: (raw: unknown, occurredAtMs?: number) => void
  _confirmHubDecisionAfterResponse: (cardId?: string, optionId?: string) => void
  _hubTopicShiftPrefix: (messages: ChatMessage[], summary: string, forceFollowUp?: boolean) => ChatMessage[]
  _hubPersistTurns: () => void
  _sendPrepInFlight?: boolean
  _scheduleMessageListViewportSync: (delayMs?: number) => void
  _flushRealtimeMessageSync: () => void
  _requestGenerationProgressSync: (taskId?: string) => void
  _scheduleGenerationProgressRefreshRetry: () => void
  _flushGenerationProgressSync: () => void
  applySkinAnalysisFromImage: (
    tempImagePath: string,
    queryTextOverride?: string,
    opt?: { retryUserMsgKey?: string },
  ) => Promise<void>
}

export function toggleMessageThinking(host: ChatControllerHost, e: WechatMiniprogram.TouchEvent): void {
  const idx = e.currentTarget.dataset.idx as number
  const key = `messages[${idx}].thinkingOpen`
  host.setData({ [key]: !host.data.messages[idx].thinkingOpen })
}

/**
 * 是否可发送（有字或有待发图）。
 * 与 pendingImages / pendingPhotoPath 同次 setData 时 `this.data` 仍是旧值，需传入 snapshot。
 */
export function computeComposerCanSend(
  host: Pick<ChatControllerHost, 'data'>,
  nextValue?: string,
  pendingImagesSnapshot?: string[],
  pendingPhotoPathSnapshot?: string | null,
): boolean {
  if (host.data.type === 'genie' && host.data.genieSending) return false
  const text = (nextValue != null ? nextValue : host.data.inputValue || '').trim()
  const imgs = pendingImagesSnapshot !== undefined ? pendingImagesSnapshot : host.data.pendingImages
  const photoPath =
    pendingPhotoPathSnapshot !== undefined
      ? pendingPhotoPathSnapshot || ''
      : host.data.pendingPhotoPath || ''
  const hasPendingPhoto = Boolean(photoPath) || imgs.length > 0
  if (!text && !hasPendingPhoto) return false
  if (host.data.type === 'genie' && host.data.genieChatNeedLogin) return false
  return true
}

export function handleComposerInput(host: ChatControllerHost, e: WechatMiniprogram.TextareaInput): void {
  const next = e.detail.value || ''
  if (host.data.type === 'genie') {
    maybeWarmWeatherLocationForInput(next)
  }
  host.setData(
    {
      inputValue: next,
      inputCanSend: computeComposerCanSend(host, next),
    },
    () => {
      host._scheduleMessageListViewportSync(0)
    },
  )
}

export function stopGenieThinking(host: ChatControllerHost): void {
  if (host.data.type !== 'genie' || !host.data.genieSending) return
  host._manualStopSending = true
  try {
    host._activeSseTask?.abort()
  } catch (err) { console.debug('[chat-controller]', err) }
  host._activeSseTask = null
  host._activeAiStream?.destroy()
  host._activeAiStream = null
  const msgs = (host.data.messages as ChatMessage[]).map((m) =>
    m.role === 'ai' && m.thinkingActive ? { ...m, thinkingActive: false } : m,
  )
  const lastAiIdx = [...msgs].reverse().findIndex((m) => m.role === 'ai')
  if (lastAiIdx >= 0) {
    const idx = msgs.length - 1 - lastAiIdx
    const target = msgs[idx]
    msgs[idx] = {
      ...target,
      content: String(target.content || '').trim() || '已停止思考',
      thinkingActive: false,
      showImageSseLoading: false,
    }
  }
  host.setData(
    {
      messages: enrichAiBubbleFlags(msgs, { genieSending: false }),
      genieSending: false,
      geniePreparingRequest: false,
      genieAwaitingFirstVisibleToken: false,
      inputCanSend: computeComposerCanSend(host, host.data.inputValue),
    },
    () => {
      host._flushRealtimeMessageSync()
    },
  )
}

/**
 * 「先聊到这里」—— 记录会话截断边界。
 */
export async function finishCurrentGenieTurn(host: ChatControllerHost): Promise<void> {
  if (host.data.type !== 'genie') return

  if (host.data.genieSending || host._activeSseTask || host._activeAiStream) {
    stopGenieThinking(host)
  }

  const working = host._hubWorkingMessages()
  const cleaned = working.map((m) => {
    if (m.hubFunctionCard && m.hubFunctionCard.cardKind === 'decision') {
      return {
        ...m,
        hubFunctionCard: {
          ...m.hubFunctionCard,
          decisionStaled: true,
          status: 'staled' as const,
        },
      }
    }
    return m
  })

  const lastMeaningfulMsg = [...cleaned].reverse().find((m) => m.role === 'user' || m.role === 'ai')
  const scrollTargetMsgKey = lastMeaningfulMsg?.msgKey || ''

  const boundaryCapsule: ChatMessage = {
    role: 'hub_turn',
    msgKey: `hub-turn-boundary-${Date.now()}`,
    content: '先聊到这里',
    scrollTargetMsgKey,
    hubSummaryVariant: 'conversation',
    sentAtMs: Date.now(),
  }
  const nextTimeline = [...cleaned, boundaryCapsule]

  const sessionId = host._historySessionId || 'local_main_session'
  ChatApi.recordSessionBoundary(sessionId).catch((err) => {
    console.warn('[onFinishCurrentTurn] recordSessionBoundary failed:', err)
  })

  host._hubFullTimeline = nextTimeline
  host._hubWindowStartKey = boundaryCapsule.msgKey || ''
  host._hubPersistTurns()
  writeGenieMessagesCache(nextTimeline)

  if (host.data.fromHub) {
    host._publishHubMessages(nextTimeline, {
      genieSending: false,
      geniePreparingRequest: false,
      genieAwaitingFirstVisibleToken: false,
      inputCanSend: computeComposerCanSend(host, host.data.inputValue),
    })
  } else {
    host.setData({
      messages: withTimeDividers([boundaryCapsule]),
      genieSending: false,
      geniePreparingRequest: false,
      genieAwaitingFirstVisibleToken: false,
      inputCanSend: computeComposerCanSend(host, host.data.inputValue),
    })
  }

  wx.showToast({ title: '已开启新话题', icon: 'success', duration: 1500 })
}

export function handleChatSend(host: ChatControllerHost): void {
  const text = host.data.inputValue.trim()
  if (text || host.data.pendingImages.length) host.collapsePreparation()

  if (host.data.type === 'genie') {
    if (host.data.genieChatNeedLogin) {
      wx.showToast({ title: '请先登录后再发送', icon: 'none' })
      return
    }
    if (host.data.genieSending) {
      stopGenieThinking(host)
    }
    if (host.data.pendingImages.length > 0) {
      const imagePath = host.data.pendingImages[0]
      host.setData({
        pendingImages: host.data.pendingImages.slice(1),
        inputCanSend: computeComposerCanSend(host, host.data.inputValue, host.data.pendingImages.slice(1)),
        ...host._msgListHeightsDataForInputStrip(host.data.pendingImages.length > 1),
      })
      void host.applySkinAnalysisFromImage(imagePath)
      return
    }
    if (!text) return
    void sendGenieTextMessage(host, text)
    return
  }

  if (!text) return

  if (host.data.type === 'report') {
    if (host.data.reportSending) return
    void sendReportTextMessage(host, text)
    return
  }

  const rawExisting = (host.data.messages as ChatMessage[]).filter((m) => m.role !== 'time')
  const messages = [
    ...rawExisting,
    {
      role: 'user' as const,
      msgType: 'text' as const,
      msgKey: `txt-${Date.now()}`,
      content: text,
      sentAtMs: Date.now(),
    },
  ]
  host.setData({
    messages: withTimeDividers(messages),
    inputValue: '',
    inputCanSend: false,
    scrollToId: host.data.fromHub ? 'msg-list-tail-anchor' : `msg-${messages.length - 1}`,
  })
}

export function handleSendAction(host: ChatControllerHost): void {
  if (host.data.type === 'genie' && host.data.genieSending) {
    stopGenieThinking(host)
    return
  }
  handleChatSend(host)
}

export function handleRetryUserMessage(host: ChatControllerHost, e: WechatMiniprogram.Touch): void {
  const ds = (e.currentTarget as { dataset?: { msgKey?: string } })?.dataset
  const k = ds?.msgKey
  if (!k || host.data.type !== 'genie') return
  if (host.data.genieSending || host._activeSseTask || host._activeAiStream) return
  const raw = (host.data.messages as ChatMessage[]).filter((m) => m.role !== 'time')
  const m = raw.find((x) => x.msgKey === k && x.role === 'user')
  if (!m || m.sendStatus !== 'failed') return
  if (m.msgType === 'image') {
    const retrySrc = m.imageUrl || m.remoteImageUrl || ''
    if (!retrySrc) return
    void host.applySkinAnalysisFromImage(retrySrc, m.content, { retryUserMsgKey: k })
    return
  }
  void sendGenieTextMessage(host, String(m.content || ''), {
    retryUserMsgKey: k,
    cardId: m.decisionCardId,
    optionId: m.decisionOptionId,
    idempotencyKey: m.decisionIdempotencyKey,
  })
}

/**
 * 优先：本地缓存 → 已有会话列表 → createSession
 */
export async function ensureGenieSessionId(): Promise<string | null> {
  try {
    const s = wx.getStorageSync(accountStorageKey(MOJING_CHAT_SESSION_STORAGE_KEY))
    if (typeof s === 'string' && s) {
      console.log('[chat-detail] 使用缓存 sessionId')
      return s
    }
  } catch (err) { console.debug('[chat-controller]', err) }

  if (USE_LOCAL_PRIVATE_MODE) {
    const sid = 'local_main_session'
    try {
      wx.setStorageSync(accountStorageKey(MOJING_CHAT_SESSION_STORAGE_KEY), sid)
    } catch (err) { console.debug('[chat-controller]', err) }
    return sid
  }

  console.log('[chat-detail] 拉取会话列表以复用 sessionId…')
  const listRes = await ChatApi.listSessions(
    { pageNo: 1, pageSize: 10, type: 0 },
    { showLoading: false, showError: true, auth: true },
  )
  if (listRes.code === 0 && listRes.data?.list?.length) {
    const hit = listRes.data.list.find((x) => x.sessionId)
    if (hit?.sessionId) {
      try {
        wx.setStorageSync(accountStorageKey(MOJING_CHAT_SESSION_STORAGE_KEY), hit.sessionId)
      } catch (err) { console.debug('[chat-controller]', err) }
      console.log('[chat-detail] 复用已有会话', hit.sessionId)
      return hit.sessionId
    }
  }

  console.log('[chat-detail] 无可用会话，创建新会话…')
  const createRes = await ChatApi.createSession(
    { type: 0, title: '魔镜精灵' },
    { showLoading: false, showError: true, auth: true },
  )
  if (createRes.code !== 0 || !createRes.data?.sessionId) {
    console.warn('[chat-detail] createSession 失败', createRes)
    return null
  }
  const sid = createRes.data.sessionId
  try {
    wx.setStorageSync(accountStorageKey(MOJING_CHAT_SESSION_STORAGE_KEY), sid)
  } catch (err) { console.debug('[chat-controller]', err) }
  console.log('[chat-detail] 已创建会话', sid)
  return sid
}

/**
 * 魔镜精灵：POST /chat/message/send（SSE）
 */
export async function sendGenieTextMessage(
  host: ChatControllerHost,
  text: string,
  opt?: {
    retryUserMsgKey?: string
    cardId?: string
    optionId?: string
    idempotencyKey?: string
  },
): Promise<void> {
  if (host._sendPrepInFlight) return
  host._sendPrepInFlight = true
  try {
    if (!getAccessToken()) {
      wx.showToast({ title: '请先登录后再发送', icon: 'none' })
      host._hubFullTimeline = []
      host._hubWindowStartKey = ''
      host._applyProgressUi([], [], {
        genieChatNeedLogin: true,
        ...host._msgListHeightsDataForInputStrip(false, false),
      })
      host._setMessages([])
      return
    }
    if (host.data.fromHub) {
      const online = await host._ensureOnlineForHubAction()
      if (!online) return
      host._hubViewingHistory = false
      host._hubHasLeftListTop = false
      host._hubHistoryRevealBlockedUntil = Date.now() + 1200
    }
    const stripped = String(text || '').trim()
    if (stripped) host._dismissHubPreamble(true)
    if (!stripped) {
      host.setData({
        genieSending: false,
        genieAwaitingFirstVisibleToken: false,
        inputCanSend: computeComposerCanSend(host, host.data.inputValue),
      })
      return
    }
    console.log('[chat-detail] 发送消息，调用 /chat/message/send', stripped)
    sseDiag.markSend()
    host._genieLastSendAt = Date.now()
    if (host._activeSseTask || host._activeAiStream) {
      try {
        host._activeSseTask?.abort()
      } catch (err) { console.debug('[chat-controller]', err) }
      host._activeSseTask = null
      host._activeAiStream?.destroy()
      host._activeAiStream = null
    }
    host._manualStopSending = false
    host.setData({
      genieSending: true,
      geniePreparingRequest: true,
      genieAwaitingFirstVisibleToken: false,
      inputCanSend: false,
    })
  } finally {
    host._sendPrepInFlight = false
  }
  const stripped = String(text || '').trim()
  let shouldSyncGenerationProgress =
    isSkinDiaryGenerationIntent(stripped) || isDeepReportGenerationIntent(stripped)

  let userMsg: ChatMessage
  let withAiPlaceholder: ChatMessage[]
  let aiMsgKey = ''

  if (opt?.retryUserMsgKey) {
    const raw = host._hubWorkingMessages()
    const uidx = raw.findIndex((m) => m.msgKey === opt.retryUserMsgKey && m.role === 'user')
    if (uidx < 0) {
      host.setData({
        genieSending: false,
        geniePreparingRequest: false,
        genieAwaitingFirstVisibleToken: false,
        inputCanSend: computeComposerCanSend(host, host.data.inputValue),
      })
      return
    }
    const u = raw[uidx]
    if (u.sendStatus !== 'failed' || u.msgType !== 'text') {
      host.setData({
        genieSending: false,
        geniePreparingRequest: false,
        genieAwaitingFirstVisibleToken: false,
        inputCanSend: computeComposerCanSend(host, host.data.inputValue),
      })
      return
    }
    const { sendStatus: _rs, ...uRest } = u
    userMsg = {
      ...uRest,
      content: stripped,
      decisionCardId: opt?.cardId || u.decisionCardId,
      decisionOptionId: opt?.optionId || u.decisionOptionId,
      decisionIdempotencyKey: opt?.idempotencyKey || u.decisionIdempotencyKey,
    }
    const base = raw.map((m, i) => (i === uidx ? userMsg : m))
    const ensured = ensureAiMessageAfterUser(
      base,
      userMsg.msgKey,
      (existing) => resetAiReplyPlaceholder(existing, '…', {
        thinkingActive: false,
        showThinkingBubble: true,
      }),
    )
    withAiPlaceholder = ensured.messages
    aiMsgKey = ensured.aiMsgKey
    host._setMessages(
      withAiPlaceholder,
      {
        genieSending: true,
        genieAwaitingFirstVisibleToken: true,
      },
      () => {
        host._scheduleMessageListViewportSync(0)
      },
    )
  } else {
    userMsg = {
      role: 'user',
      msgType: 'text',
      msgKey: `txt-${Date.now()}`,
      content: stripped,
      sentAtMs: Date.now(),
      decisionCardId: opt?.cardId,
      decisionOptionId: opt?.optionId,
      decisionIdempotencyKey: opt?.idempotencyKey,
    }
    const withoutTime = host._hubWorkingMessages()
    const forceFollowUp = Boolean(opt?.cardId)
    const hubTurnPrefix = host._hubTopicShiftPrefix(withoutTime, stripped, forceFollowUp)
    const turnBase = withoutTime
    if (!turnBase.length && hubTurnPrefix[0]?.msgKey) {
      host._hubWindowStartKey = hubTurnPrefix[0].msgKey
      host._hubViewingHistory = false
    }
    const baseMessages = [...turnBase, ...hubTurnPrefix, userMsg]
    const aiMsgKeyN = nextLocalAiMsgKey()
    aiMsgKey = aiMsgKeyN
    withAiPlaceholder = [
      ...baseMessages,
      {
        role: 'ai',
        msgKey: aiMsgKeyN,
        content: '…',
        showThinking: false,
        thinkingOpen: false,
        sentAtMs: Date.now(),
        showThinkingBubble: true,
      },
    ]
    host._setMessages(withAiPlaceholder, {
      inputValue: '',
      inputCanSend: false,
      genieSending: true,
      genieAwaitingFirstVisibleToken: true,
      scrollToId: 'msg-list-tail-anchor',
    })
    host._hubPersistTurns()
  }

  if (!aiMsgKey || !withAiPlaceholder.some((m) => m.role === 'ai' && m.msgKey === aiMsgKey)) {
    const ensured = ensureAiMessageAfterUser(
      withAiPlaceholder,
      userMsg.msgKey,
      (existing) => resetAiReplyPlaceholder(existing, '…', {
        thinkingActive: false,
        showThinkingBubble: true,
      }),
    )
    withAiPlaceholder = ensured.messages
    aiMsgKey = ensured.aiMsgKey
  }

  const userMsgKey = userMsg.msgKey as string
  const clearUserFailedAfterFirstChunk = () => {
    host._setMessages(
      mapPatchUserByKey(
        host._hubWorkingMessages(),
        userMsgKey,
        (m) => {
          const o: ChatMessage = { ...m }
          delete o.sendStatus
          return o
        },
        { genieSending: host.data.genieSending },
      ),
    )
  }
  const markUserFailed = () => {
    host._setMessages(
      mapPatchUserByKey(
        host._hubWorkingMessages(),
        userMsgKey,
        (m) => ({ ...m, sendStatus: 'failed' as const }),
        { genieSending: false },
      ),
      {
        genieAwaitingFirstVisibleToken: false,
      },
    )
  }

  let hasVisibleStreamOutput = false
  host._liveDecisionCardTimes = {}
  const stream = createAiProtocolStream({
    initialMessages: withAiPlaceholder as AiProtocolStreamMessage[],
    firstAiMsgKey: aiMsgKey,
    onChange: (next) => {
      const nextHasVisibleOutput =
        hasVisibleStreamOutput
        || next.some((m) => m.role === 'ai' && isVisibleAiStreamContent(m.content))
      hasVisibleStreamOutput = nextHasVisibleOutput
      const display = next
        .map((m) => {
          if (m.role === 'ai' && !String(m.content || '').trim()) {
            return { ...m, content: '…', showThinkingBubble: !nextHasVisibleOutput }
          }
          return { ...m, showThinkingBubble: false }
        })
        .filter((m) => !(m.role === 'ai' && nextHasVisibleOutput && !isVisibleAiStreamContent(m.content))) as ChatMessage[]
      host._setMessages(
        host._withServerHubCards(display),
        {
          genieSending: host.data.genieSending,
          genieAwaitingFirstVisibleToken: !nextHasVisibleOutput,
          scrollToId: host.data.fromHub ? 'msg-list-tail-anchor' : '',
        },
        () => {
          host._scheduleMessageListViewportSync(0)
        },
      )
    },
  })
  host._activeAiStream = stream
  let gotFirstData = false
  let gotServerCard = false
  let streamConnected = false
  const markStreamConnected = () => {
    if (streamConnected || host._isUnloading || host._manualStopSending) return
    streamConnected = true
    host._setMessages(host._hubWorkingMessages(), {
      geniePreparingRequest: false,
      genieAwaitingFirstVisibleToken: true,
      genieSending: true,
    })
  }

  try {
    const sessionId = await ensureGenieSessionId()
    if (host._manualStopSending) return
    if (!sessionId) {
      wx.showToast({ title: '无法创建或获取会话', icon: 'none' })
      stream.destroy()
      host._setMessages(
        mapPatchUserByKey(
          host._hubWorkingMessages(),
          userMsgKey,
          (m) => ({ ...m, sendStatus: 'failed' as const }),
          { genieSending: false },
        ),
        {
          genieSending: false,
          geniePreparingRequest: false,
          genieAwaitingFirstVisibleToken: false,
          inputCanSend: computeComposerCanSend(host, host.data.inputValue),
        },
      )
      host._activeAiStream = null
      return
    }

    host._setMessages(host._hubWorkingMessages(), {
      geniePreparingRequest: false,
      genieAwaitingFirstVisibleToken: true,
      genieSending: true,
    })
    sseDiag.markRequestStart()
    const textIdempotencyKey = opt?.idempotencyKey || `client_msg_${userMsgKey}`
    await ChatApi.sendMessageStream(
      {
        sessionId,
        messageType: 'text',
        content: stripped,
        cardId: opt?.cardId,
        optionId: opt?.optionId,
        idempotencyKey: textIdempotencyKey,
      },
      {
        onFirstChunk: () => {
          markStreamConnected()
        },
        onCard: (card) => {
          if (mapServerFunctionCard(card)) {
            gotServerCard = true
            markStreamConnected()
            clearUserFailedAfterFirstChunk()
          }
          host._applyServerFunctionCard(card)
        },
        onData: (chunk: string) => {
          markStreamConnected()
          host._confirmHubDecisionAfterResponse(opt?.cardId, opt?.optionId)
          if (!gotFirstData) {
            gotFirstData = true
            sseDiag.markFirstSseEvent()
            clearUserFailedAfterFirstChunk()
          }
          sseDiag.recordSseEvent('data')
          if (!sseDiag.hasFirstContentShown()) {
            const visible = chunk.replace(/^\[(CHAT|TOOL|BREAK|NEED_TOOL)\]\d*/g, '').trim()
            if (visible) sseDiag.markFirstContentShown()
          }
          stream.feed(chunk)
        },
        onTask: (task) => {
          host._activeSseTask = task
        },
        onDone: (doneData) => {
          sseDiag.markDone()
          stream.flush()
          if (gotFirstData && !gotServerCard && !host._isUnloading) {
            const jumped = withQuickJumpOnAiMessage(host._hubWorkingMessages(), aiMsgKey, stripped)
            if (jumped) host._setMessages(jumped)
          }
          const decisionReplay = doneData?.decision_replay === true || doneData?.decisionReplay === true
          host._confirmHubDecisionAfterResponse(opt?.cardId, opt?.optionId)
          const recentAiText = host._hubWorkingMessages()
            .filter((message) => message.role === 'ai')
            .slice(-3)
            .map((message) => String(message.content || ''))
            .join('\n')
          if (isSkinDiaryProgressSubmission(recentAiText) || isDeepReportGenerationIntent(recentAiText)) {
            shouldSyncGenerationProgress = true
          }
          if (decisionReplay && !host._isUnloading) {
            clearUserFailedAfterFirstChunk()
            const withoutReplayPlaceholder = host._hubWorkingMessages().filter(
              (message) => !(
                message.role === 'ai'
                && message.msgKey === aiMsgKey
                && !isVisibleAiStreamContent(message.content)
              ),
            )
            host._setMessages(host._withServerHubCards(withoutReplayPlaceholder), {
              genieAwaitingFirstVisibleToken: false,
            })
          } else if (!gotFirstData && gotServerCard && !host._isUnloading) {
            host._setMessages(
              host._hubWorkingMessages().filter(
                (message) => message.msgKey !== aiMsgKey || isVisibleAiStreamContent(message.content),
              ),
              { genieAwaitingFirstVisibleToken: false },
            )
          } else if (!gotFirstData && !host._isUnloading) {
            markUserFailed()
          }
          writeGenieMessagesCache(host._hubWorkingMessages())
          console.log('[chat-detail] SSE 结束')
        },
        onError: (err) => {
          if (host._isUnloading || host._manualStopSending) return
          console.error('[chat-detail] SSE onError', err)
        },
      },
    )
  } catch (e) {
    if (host._isUnloading) return
    if (host._manualStopSending) return
    console.error('[chat-detail] sendGenieTextMessage 异常', e)
    stream.destroy()
    if (gotServerCard) {
      clearUserFailedAfterFirstChunk()
      if (!gotFirstData) {
        host._setMessages(
          host._hubWorkingMessages().filter((message) => message.msgKey !== aiMsgKey),
          { genieAwaitingFirstVisibleToken: false },
        )
      }
      host._requestGenerationProgressSync()
      return
    }
    markUserFailed()
    const errorText = e instanceof Error ? e.message : String(e || '')
    const decisionCardInvalid =
      Boolean(opt?.cardId && opt?.optionId)
      && /CARD_(?:NOT_FOUND|OPTION_INVALID)|CARD_DECISION/i.test(errorText)
    wx.showToast({
      title: decisionCardInvalid
        ? '这张决策卡已失效，请重新加载'
        : isLikelyNetworkFailure(e)
          ? '网络不可用'
          : (host.data.fromHub ? '发送失败，请重试' : '网络异常'),
      icon: 'none',
    })
  } finally {
    sseDiag.printReport()
    host._activeSseTask = null
    host._activeAiStream = null
    host._manualStopSending = false
    if (!host._isUnloading) {
      host._setMessages(
        host._hubWorkingMessages(),
        {
          genieSending: false,
          geniePreparingRequest: false,
          genieAwaitingFirstVisibleToken: false,
          inputCanSend: computeComposerCanSend(host, host.data.inputValue),
        },
        () => {
          host._flushRealtimeMessageSync()
        },
      )
      writeGenieMessagesCache(host._hubWorkingMessages())
    }
    if (shouldSyncGenerationProgress) {
      host._requestGenerationProgressSync()
      host._scheduleGenerationProgressRefreshRetry()
    }
    host._flushGenerationProgressSync()
  }
}

/** 加载深度报告历史消息（/deep-report/chat/init） */
export async function loadDeepReportHistory(host: ChatControllerHost): Promise<void> {
  try {
    const res = await DeepReportChatApi.init({ reportId: host.data.reportId })
    const { recentMessages } = res
    if (!recentMessages || recentMessages.length === 0) {
      host.setData({ historyLoading: false }, () => {
        host._scheduleMessageListViewportSync(0)
      })
      return
    }
    const messages = mapDeepReportChatHistory(recentMessages).map((m, i) => ({
      role: m.role,
      msgType: 'text' as const,
      msgKey: `hist-${i}`,
      content: m.content,
    }))
    host.setData({ messages, historyLoading: false, scrollToId: `msg-${messages.length - 1}` }, () => {
      host._scheduleMessageListViewportSync(0)
    })
  } catch (e) {
    console.error('[chat-detail][report] init 失败', e)
    host.setData({ historyLoading: false }, () => {
      host._scheduleMessageListViewportSync(0)
    })
  }
}

/** 发送深度报告消息并流式展示 AI 回复 */
export async function sendReportTextMessage(host: ChatControllerHost, text: string): Promise<void> {
  const userMsg = {
    role: 'user' as const,
    msgType: 'text' as const,
    msgKey: `txt-${Date.now()}`,
    content: text,
  }
  const aiMsgKey = `ai-${Date.now()}`
  const withPlaceholder = [
    ...host.data.messages,
    userMsg,
    { role: 'ai' as const, msgType: 'text' as const, msgKey: aiMsgKey, content: '' },
  ]
  host.setData({
    messages: withPlaceholder,
    inputValue: '',
    scrollToId: `msg-${withPlaceholder.length - 1}`,
    reportSending: true,
  })

  host._activeAiStream?.destroy()
  const protocolStream = createAiProtocolStream({
    initialMessages: withPlaceholder as AiProtocolStreamMessage[],
    firstAiMsgKey: aiMsgKey,
    onChange: (next) => {
      const messages = next as ChatMessage[]
      host.setData({
        messages,
        scrollToId: `msg-${messages.length - 1}`,
      })
    },
  })
  host._activeAiStream = protocolStream

  const showReportStreamError = (message: string) => {
    const currentReplyStartIndex = withPlaceholder.length - 1
    const hasVisibleAiContent = (host.data.messages as ChatMessage[])
      .slice(currentReplyStartIndex)
      .some((item) => item.role === 'ai' && String(item.content || '').trim())
    if (hasVisibleAiContent) return
    const messages = (host.data.messages as ChatMessage[]).map((item) =>
      item.msgKey === aiMsgKey ? { ...item, content: message } : item,
    )
    host.setData({ messages })
  }

  let streamErrorShown = false
  try {
    await DeepReportChatApi.sendMessageStream(text, { reportId: host.data.reportId }, {
      onData: (chunk) => {
        if (/^[a-z_]+\(/.test(chunk.trim())) return
        protocolStream.feed(chunk)
      },
      onDone: () => {
        protocolStream.flush()
        host._activeAiStream = null
        host.setData({ reportSending: false })
      },
      onError: (err) => {
        console.error('[chat-detail][report] SSE error', err)
        protocolStream.destroy()
        host._activeAiStream = null
        streamErrorShown = true
        showReportStreamError('回复出错，请重试')
        host.setData({ reportSending: false })
      },
    })
  } catch (e) {
    console.error('[chat-detail][report] sendReportTextMessage 异常', e)
    protocolStream.destroy()
    host._activeAiStream = null
    if (!streamErrorShown) {
      showReportStreamError('网络异常，请重试')
    }
    host.setData({ reportSending: false })
  }
}
