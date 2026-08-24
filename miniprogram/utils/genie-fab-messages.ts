import { ChatApi, type ChatMessageVO } from '../api/chat'
import { formatChatHistoryAiPlainText, splitChatHistoryAiToBubbleTexts } from './ai-protocol-stream'
import { getAccessToken } from './request'

/** 与 chat-detail / chat 首页一致 */
const MOJING_CHAT_SESSION_STORAGE_KEY = 'mojing-chat-active-session-id'

function accountSessionStorageKey(): string {
  try {
    const raw = wx.getStorageSync('userInfo')
    const id = raw && typeof raw === 'object' ? Number((raw as Record<string, unknown>).userId || 0) : 0
    return `${MOJING_CHAT_SESSION_STORAGE_KEY}:${id > 0 ? id : 'anonymous'}`
  } catch {
    return `${MOJING_CHAT_SESSION_STORAGE_KEY}:anonymous`
  }
}

export interface GenieFabMessageItem {
  role: 'ai' | 'user'
  content: string
  msgKey: string
}

/** 与 loadChatHistoryFromApi、角标计算共用 */
export interface GenieFabHistoryResult {
  messages: GenieFabMessageItem[]
  /** getHistory 原始列表：sendTime 倒序，[0] 为最新一条 */
  rawListDesc: ChatMessageVO[]
}

/**
 * 对话首页 / 会话列表副标题：优先展示 **最新一条 AI 回复**。
 * 若最新一条是你刚发的用户消息（精灵尚未落库回复），则展示上一条 AI 内容，避免副标题像「未读的是我自己」。
 */
export function pickGenieSessionListPreview(rawDesc: ChatMessageVO[]): string {
  const list = rawDesc || []
  if (!list.length) return ''

  // 取最新一条 AI 消息的最后一个气泡文本作为预览
  const latestAi = list.find((m) => m.senderType === 'ai')
  if (latestAi) {
    const bubbles = splitChatHistoryAiToBubbleTexts(latestAi.content || '', latestAi.messageType)
    if (bubbles.length > 0) {
      const lastBubble = bubbles[bubbles.length - 1]
      if (lastBubble.length > 36) return `${lastBubble.slice(0, 36)}…`
      return lastBubble
    }
  }

  // 兜底：无 AI 消息时取最新一条任意消息
  const items = mapHistoryToMessageList(list)
  const pick = items[0]
  if (!pick) return ''
  const text = (pick.content || '').trim()
  if (!text) return ''
  if (text.length > 36) return `${text.slice(0, 36)}…`
  return text
}

function mapHistoryToMessageList(rows: ChatMessageVO[]): GenieFabMessageItem[] {
  const out: GenieFabMessageItem[] = []
  ;(rows || []).forEach((m, i) => {
    const role: 'ai' | 'user' = m.senderType === 'user' ? 'user' : 'ai'
    let content = (m.content || '').trim()
    if (!content && m.voiceText) content = m.voiceText
    if (!content && m.imageUrl) content = '[图片]'
    if (!content && m.voiceUrl) content = '[语音]'
    if (role === 'ai' && content) {
      content = formatChatHistoryAiPlainText(content, m.messageType)
    }
    if (!content) {
      return
    }
    out.push({
      role,
      content,
      msgKey: m.messageId || `hist-${i}`,
    })
  })
  return out
}

/** 并发去重：对话首页、genie-chat-fab、列表详情共用同一请求 */
let inflight: Promise<GenieFabHistoryResult> | null = null

/** 从倒序历史里取「最新一条」的发送时间（兼容 sendTime 偶发为空时向下找） */
export function pickLatestSendTimeRaw(rows: ChatMessageVO[]): unknown {
  if (!rows?.length) return undefined
  const t0 = rows[0]?.sendTime
  if (t0 != null && t0 !== '') return t0
  for (const m of rows) {
    if (m?.sendTime != null && m.sendTime !== '') return m.sendTime
  }
  return undefined
}

/**
 * 会话列表接口里的 lastMessage.sendTime（部分情况下比单条消息更早落库，作时间兜底）。
 */
export async function fetchGenieSessionListLastSendTime(): Promise<unknown> {
  if (!getAccessToken()) return undefined
  let sessionId = ''
  try {
    const s = wx.getStorageSync(accountSessionStorageKey())
    if (typeof s === 'string' && s) sessionId = s
  } catch {
    return undefined
  }
  const listRes = await ChatApi.listSessions(
    { pageNo: 1, pageSize: 20, type: 0 },
    { showLoading: false, showError: false, auth: true },
  )
  if (listRes.code !== 0 || !listRes.data?.list?.length) return undefined
  const hit = sessionId
    ? listRes.data.list.find((x) => x.sessionId === sessionId)
    : listRes.data.list.find((x) => x.sessionId)
  return hit?.lastMessage?.sendTime
}

async function fetchHistory(): Promise<GenieFabHistoryResult> {
  if (!getAccessToken()) {
    return { messages: [], rawListDesc: [] }
  }

  let sessionId = ''
  try {
    const s = wx.getStorageSync(accountSessionStorageKey())
    if (typeof s === 'string' && s) sessionId = s
  } catch {
    /* ignore */
  }

  if (!sessionId) {
    const listRes = await ChatApi.listSessions(
      { pageNo: 1, pageSize: 10, type: 0 },
      { showLoading: false, showError: false, auth: true },
    )
    if (listRes.code === 0 && listRes.data?.list?.length) {
      const first = listRes.data.list.find((s) => s.sessionId)
      sessionId = first?.sessionId || ''
      if (sessionId) {
        try {
          wx.setStorageSync(accountSessionStorageKey(), sessionId)
        } catch {
          /* ignore */
        }
      }
    }
  }

  if (!sessionId) {
    return { messages: [], rawListDesc: [] }
  }

  const histRes = await ChatApi.getHistory(
    { sessionId, pageNo: 1, pageSize: 50 },
    { showLoading: false, showError: false, auth: true },
  )

  if (histRes.code !== 0 || !histRes.data?.list?.length) {
    return { messages: [], rawListDesc: [] }
  }

  const rawListDesc = histRes.data.list
  return {
    messages: mapHistoryToMessageList(rawListDesc),
    rawListDesc,
  }
}

/**
 * 拉取魔镜精灵会话历史（含原始 VO，供首页时间与未读角标）。
 * @param bustCache 为 true 时丢弃进行中的去重 Promise，重新请求（对话首页 onShow 用，避免发消息后仍命中旧请求）。
 */
export function loadGenieFabHistoryFull(bustCache?: boolean): Promise<GenieFabHistoryResult> {
  if (bustCache) {
    inflight = null
  }
  if (inflight) return inflight
  inflight = fetchHistory().catch((e) => {
    console.error('[genie-fab-messages] loadGenieFabHistoryFull', e)
    return { messages: [], rawListDesc: [] } as GenieFabHistoryResult
  })
  void inflight.finally(() => {
    inflight = null
  })
  return inflight
}

/**
 * 仅消息列表（半屏弹窗等）。
 * API 与 {@link loadGenieFabHistoryFull} 的 messages 均为 sendTime 倒序（[0] 最新）；
 * 半屏气泡需与全屏会话页一致：时间正序展示（旧在上、新在下），此处反转。
 */
export function loadGenieFabMessageList(): Promise<GenieFabMessageItem[]> {
  return loadGenieFabHistoryFull().then((r) => [...r.messages].reverse())
}
