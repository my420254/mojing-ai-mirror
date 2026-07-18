import { splitChatHistoryAiToBubbleTexts } from './ai-protocol-stream'

export interface SkinDiaryChatHistoryItem {
  role: string
  content: string
}

export interface SkinDiaryChatTextBubble {
  role: 'user' | 'ai'
  text: string
}

/**
 * 肌肤日记历史消息使用与主对话相同的 AI 协议语义。
 * 用户消息保持一条；AI 的 [BREAK]/[TOOL] 边界转换成独立气泡且不展示控制标记。
 */
export function mapSkinDiaryChatHistory(
  messages: SkinDiaryChatHistoryItem[],
): SkinDiaryChatTextBubble[] {
  return [...messages].reverse().reduce<SkinDiaryChatTextBubble[]>((bubbles, message) => {
    if (message.role === 'user') {
      const text = String(message.content || '').trim()
      if (text) bubbles.push({ role: 'user', text })
      return bubbles
    }
    splitChatHistoryAiToBubbleTexts(message.content || '', 'text')
      .forEach((text) => bubbles.push({ role: 'ai', text }))
    return bubbles
  }, [])
}

/** 肌肤日记对话页底部入口必须打开当前绑定记录，不能再切到“最新”页面猜测。 */
export function skinDiaryChatEntryRoute(recordId?: string | number | null): string {
  const id = String(recordId ?? '').trim()
  return id
    ? `/pages/skin-diary-history-detail/index?historyRecordId=${encodeURIComponent(id)}`
    : ''
}
