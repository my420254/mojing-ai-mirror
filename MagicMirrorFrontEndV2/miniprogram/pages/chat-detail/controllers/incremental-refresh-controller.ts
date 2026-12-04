import { ChatApi } from '../../../api/chat'
import { splitChatHistoryAiToBubbleTexts } from '../../../utils/ai-protocol-stream'
import { stripTimeMessages } from '../../../utils/hub-turn-state'
import { getAccessToken } from '../../../utils/request'
import { getStoredUserId } from '../../../utils/user-info'
import {
  accountStorageKey,
  applyFirstAiWelcomeNickname,
  enrichAiBubbleFlags,
  isOptimisticPhotoMatch,
  isTempAiMessageKey,
  isTempUserMessageKey,
  mapHistoryVosToMessages,
  messageKeyBase,
  normalizeMessageTextForDedupe,
  parseSendTimeMs,
  sortConversationByTime,
  withTimeDividers,
  type ChatMessage,
} from '../session-helpers'

export const MOJING_CHAT_SESSION_STORAGE_KEY = 'mojing-chat-active-session-id'

export interface IncrementalRefreshHost {
  _isUnloading: boolean
  _chatAccountVersion: number
  _activeSseTask: unknown
  _activeAiStream: unknown
  _historyLoadInFlight: unknown
  _photoCompactOverrides: Record<string, boolean>
  _hubFullTimeline: ChatMessage[]
  data: {
    genieSending?: boolean
    fromHub?: boolean
    messages: ChatMessage[]
  }
  _hubWorkingMessages: () => ChatMessage[]
  _withHubResultMessages: (messages: ChatMessage[]) => ChatMessage[]
  _setMessages: (messages: ChatMessage[], extra?: Record<string, unknown>, cb?: () => void) => void
}

export async function runIncrementalRefresh(
  host: IncrementalRefreshHost,
  opts?: { preserveScroll?: boolean },
): Promise<void> {
  if (host.data.genieSending || host._activeSseTask || host._activeAiStream) return
  if (host._historyLoadInFlight) return
  if (!getAccessToken()) return
  const accountId = getStoredUserId()
  const accountVersion = host._chatAccountVersion

  try {
    let sessionId = ''
    try {
      const s = wx.getStorageSync(accountStorageKey(MOJING_CHAT_SESSION_STORAGE_KEY))
      if (typeof s === 'string' && s) sessionId = s
    } catch (err) { console.debug('[incremental-refresh-controller]', err) }

    if (!sessionId) {
      const listRes = await ChatApi.listSessions(
        { pageNo: 1, pageSize: 10, type: 0 },
        { showLoading: false, showError: false, auth: true },
      )
      if (accountId !== getStoredUserId() || accountVersion !== host._chatAccountVersion) return
      if (listRes.code === 0 && listRes.data?.list?.length) {
        const first = listRes.data.list.find((x) => x.sessionId)
        sessionId = first?.sessionId || ''
        if (sessionId) {
          try {
            wx.setStorageSync(accountStorageKey(MOJING_CHAT_SESSION_STORAGE_KEY), sessionId)
          } catch (err) { console.debug('[incremental-refresh-controller]', err) }
        }
      }
    }

    if (!sessionId) return

    const histRes = await ChatApi.getHistory(
      { sessionId, pageNo: 1, pageSize: 100 },
      { showLoading: false, showError: false, auth: true },
    )
    if (host._isUnloading || accountId !== getStoredUserId() || accountVersion !== host._chatAccountVersion) return
    if (histRes.code !== 0 || !histRes.data?.list?.length) return

    const currentMessages = host.data.fromHub
      ? host._hubWorkingMessages()
      : (host.data.messages as ChatMessage[])

    const existingKeys = new Set<string>()
    const tempUserMessages: Array<{ content: string; sentAtMs: number }> = []
    const sseAiTempContents = new Set<string>()

    currentMessages.forEach((m) => {
      if (m.role === 'time') return
      const key = m.msgKey || ''
      existingKeys.add(key)
      existingKeys.add(messageKeyBase(key))
      if (m.role === 'user' && isTempUserMessageKey(key)) {
        const content = normalizeMessageTextForDedupe(m.content)
        if (content) tempUserMessages.push({ content, sentAtMs: m.sentAtMs || 0 })
      }
      if (m.hubFunctionCard?.cardId) existingKeys.add(m.hubFunctionCard.cardId)
      if (m.hubResultCard?.cardId) existingKeys.add(m.hubResultCard.cardId)
      if (m.role === 'ai' && isTempAiMessageKey(key)) {
        const c = normalizeMessageTextForDedupe(m.content)
        if (c) sseAiTempContents.add(c)
      }
    })

    const currentRaw = currentMessages.filter((m) => m.role !== 'time')
    const currentKeys = new Set<string>()
    const dedupedCurrentRaw = currentRaw.filter((row) => {
      const key = String(row.msgKey || '')
      if (!key || currentKeys.has(key)) return !key
      currentKeys.add(key)
      return true
    })
    const removedLocalKeys = new Set<string>()
    const appendedMessages: ChatMessage[] = []
    const appendedKeys = new Set<string>()

    const markLocalRowsForReplacement = (rows: ChatMessage[]) => {
      rows.forEach((row) => {
        if (row.msgKey) removedLocalKeys.add(row.msgKey)
      })
    }

    const tempAiRows = currentRaw.filter((row) => row.role === 'ai' && isTempAiMessageKey(row.msgKey))

    const appendServerRows = (rows: ChatMessage[]) => {
      rows.forEach((row) => {
        const key = String(row.msgKey || '')
        if (!key || appendedKeys.has(key)) return
        const cardId = row.hubFunctionCard?.cardId || row.hubResultCard?.cardId
        if (cardId && existingKeys.has(cardId)) return
        appendedKeys.add(key)
        appendedMessages.push(row)
      })
    }

    for (const vo of [...histRes.data.list].reverse()) {
      const msgId = String(vo.messageId || '').trim()
      if (!msgId) continue
      const historyRows = mapHistoryVosToMessages([vo])
      const serverKey = messageKeyBase(msgId)
      const serverMessageAlreadyPresent = existingKeys.has(msgId) || existingKeys.has(serverKey)
      const sendMs = parseSendTimeMs(vo.sendTime)
      if (vo.senderType === 'user') {
        if (vo.imageUrl) {
          const photo = currentRaw.find(
            (row) =>
              row.role === 'user'
              && String(row.msgKey || '').startsWith('img-')
              && !removedLocalKeys.has(String(row.msgKey || ''))
              && isOptimisticPhotoMatch(row, vo)
              && (!sendMs || !row.sentAtMs || Math.abs(row.sentAtMs - sendMs) <= 120000),
          )
          if (photo) {
            const photoIdx = currentRaw.indexOf(photo)
            const serverPhoto = historyRows.find((item) => item.role === 'user')
            const serverPhotoMs = (serverPhoto && serverPhoto.sentAtMs) || sendMs || 0
            if (serverPhoto) {
              serverPhoto.photoTaskId = photo.photoTaskId
              serverPhoto.photoDecisionId = photo.photoDecisionId
              if (photo.remoteImageUrl && !serverPhoto.remoteImageUrl) serverPhoto.remoteImageUrl = photo.remoteImageUrl
              if (photo.mediaAssetId && !serverPhoto.mediaAssetId) serverPhoto.mediaAssetId = photo.mediaAssetId
            }
            if (photoIdx >= 0 && serverPhotoMs > 0) {
              let offset = 1
              for (let idx = photoIdx + 1; idx < currentRaw.length; idx++) {
                const trailing = currentRaw[idx]
                if (!trailing || removedLocalKeys.has(String(trailing.msgKey || ''))) continue
                if (!trailing.sentAtMs || trailing.sentAtMs <= serverPhotoMs) {
                  trailing.sentAtMs = serverPhotoMs + offset
                  offset += 1
                }
              }
            }
            const override = host._photoCompactOverrides[photo.msgKey || '']
            if (override !== undefined) host._photoCompactOverrides[msgId] = override
            markLocalRowsForReplacement([photo])
          }
        }
        const content = normalizeMessageTextForDedupe(vo.content || vo.voiceText || '')
        const matched = content
          ? tempUserMessages.find(
              (item) =>
                item.content === content
                && (!item.sentAtMs || !sendMs || Math.abs(item.sentAtMs - sendMs) <= 2 * 60 * 1000),
            )
          : undefined
        if (matched) {
          markLocalRowsForReplacement(
            currentRaw.filter(
              (row) =>
                row.role === 'user'
                && isTempUserMessageKey(row.msgKey)
                && normalizeMessageTextForDedupe(row.content) === matched.content
                && (!matched.sentAtMs || !row.sentAtMs || Math.abs(matched.sentAtMs - row.sentAtMs) <= 2 * 60 * 1000),
            ),
          )
        }
      } else {
        const parts = splitChatHistoryAiToBubbleTexts(vo.content || '', vo.messageType)
        const normalizedParts = parts.map((part) => normalizeMessageTextForDedupe(part)).filter(Boolean)
        const normalizedServerText = normalizedParts.join('')
        const candidateRows = tempAiRows.filter((row) => {
          if (!row.content || row.content === '…') return true
          const content = normalizeMessageTextForDedupe(row.content)
          const nearServerTime = !sendMs || !row.sentAtMs || Math.abs(row.sentAtMs - sendMs) <= 10 * 60 * 1000
          return (
            nearServerTime
            && (
              normalizedParts.includes(content)
              || normalizedServerText.includes(content)
              || content.includes(normalizedServerText)
            )
          )
        })
        const normalizedLocalText = candidateRows
          .map((row) => normalizeMessageTextForDedupe(row.content))
          .filter(Boolean)
          .join('')
        const matchedTempAi =
          normalizedServerText
          && (
            normalizedParts.every((part) => sseAiTempContents.has(part))
            || normalizedLocalText === normalizedServerText
            || (Boolean(normalizedLocalText)
              && (normalizedLocalText.includes(normalizedServerText)
                || normalizedServerText.includes(normalizedLocalText)))
          )
        if (matchedTempAi) markLocalRowsForReplacement(candidateRows)
      }

      if (serverMessageAlreadyPresent) continue

      appendServerRows(applyFirstAiWelcomeNickname(historyRows))
      existingKeys.add(msgId)
      existingKeys.add(serverKey)
    }

    const removedDuplicateCurrentRows = dedupedCurrentRaw.length !== currentRaw.length
    if (!appendedMessages.length && !removedLocalKeys.size && !removedDuplicateCurrentRows) return

    const merged = sortConversationByTime([
      ...dedupedCurrentRaw.filter((row) => !removedLocalKeys.has(String(row.msgKey || ''))),
      ...appendedMessages,
    ])
    const withTime = host.data.fromHub
      ? host._withHubResultMessages(merged)
      : withTimeDividers(enrichAiBubbleFlags(merged, { genieSending: false }))

    const lastIdx = withTime.length - 1
    if (host.data.fromHub) host._hubFullTimeline = stripTimeMessages(withTime)
    host._setMessages(
      withTime,
      opts?.preserveScroll
        ? {}
        : {
            scrollToId:
              host.data.fromHub && lastIdx >= 0
                ? 'msg-list-tail-anchor'
                : lastIdx >= 0
                  ? `msg-${lastIdx}`
                  : '',
          },
    )
  } catch (e) {
    console.error('[chat-detail] refreshMessagesIncremental', e)
  }
}
