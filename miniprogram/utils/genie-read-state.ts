import type { ChatMessageVO } from '../api/chat'

export const MOJING_GENIE_LAST_READ_MESSAGE_ID_KEY = 'mojing-genie-last-read-message-id'

export function getGenieLastReadMessageId(): string {
  try {
    const s = wx.getStorageSync(MOJING_GENIE_LAST_READ_MESSAGE_ID_KEY)
    return typeof s === 'string' && s ? s : ''
  } catch {
    return ''
  }
}

export function setGenieLastReadMessageId(messageId: string) {
  if (!messageId) return
  try {
    wx.setStorageSync(MOJING_GENIE_LAST_READ_MESSAGE_ID_KEY, messageId)
  } catch {
    /* ignore */
  }
}

/**
 * rawDesc：GET /chat/history 返回的列表，sendTime 倒序，[0] 为最新一条。
 * lastReadId：用户上次在魔镜精灵会话页已读到的最新消息 messageId。
 * 未读条数 = 比 lastRead 更新的消息个数 = lastRead 在倒序数组中的下标 k（k 条更新）。
 */
export function computeGenieUnread(
  rawDesc: ChatMessageVO[],
  lastReadId: string,
): { unread: boolean; unreadCount: number } {
  const list = rawDesc || []
  if (!list.length) {
    return { unread: false, unreadCount: 0 }
  }

  if (!lastReadId) {
    const n = Math.min(99, list.length)
    return { unread: n > 0, unreadCount: n }
  }

  const k = list.findIndex((m) => m.messageId === lastReadId)
  if (k < 0) {
    const n = Math.min(99, list.length)
    return { unread: n > 0, unreadCount: n }
  }
  const unreadCount = Math.min(99, k)
  return { unread: unreadCount > 0, unreadCount }
}
