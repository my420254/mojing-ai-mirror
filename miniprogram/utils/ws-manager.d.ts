export type WsMessageType = 'NEW_MESSAGE'

export interface WsMessage {
  type: WsMessageType
  sessionId: string
  messageId: string
  senderType: 'user' | 'ai'
  content?: string
  action: string
  syncPath: string
  traceId: string
}

export type OnNewMessageCallback = (message: WsMessage) => void

export interface WsManager {
  connect(): void
  disconnect(): void
  onNewMessage(callback: OnNewMessageCallback): () => void
  isActive(): boolean
}

export function normalizeMessageChanged(payload: unknown): WsMessage | null
export function createWsManager(dependencies: unknown): WsManager
export const wsManager: WsManager
