/**
 * 对话被动消息兼容适配器。
 * 名称保留以兼容现有页面；底层已统一为共享 Centrifuge `messages` 频道。
 * 用户主动发起的 AI token 流仍走 HTTP SSE。
 */

function asRecord(value) {
  return value && typeof value === 'object' && !Array.isArray(value) ? value : {}
}

function stringValue(value) {
  if (value === undefined || value === null) return ''
  return String(value).trim()
}

function normalizeMessageChanged(payload) {
  const envelope = asRecord(payload)
  if (stringValue(envelope.event_type || envelope.eventType) !== 'messages.changed') return null
  const data = asRecord(envelope.data)
  const sessionId = stringValue(data.session_id || data.sessionId || envelope.source_id || envelope.sourceId)
  if (!sessionId) return null
  return {
    type: 'NEW_MESSAGE',
    sessionId,
    messageId: stringValue(
      data.assistant_message_id || data.assistantMessageId ||
      data.user_message_id || data.userMessageId,
    ),
    senderType: 'ai',
    action: stringValue(data.action),
    syncPath: stringValue(data.sync_path || data.syncPath),
    traceId: stringValue(envelope.trace_id || envelope.traceId || data.trace_id || data.traceId),
  }
}

function createWsManager(dependencies) {
  const client = dependencies.client
  const listeners = new Set()
  let unsubscribeEvents = null

  function ensureSubscribed() {
    if (unsubscribeEvents) return
    unsubscribeEvents = client.subscribe('messages', (payload) => {
      const event = normalizeMessageChanged(payload)
      if (!event) return
      listeners.forEach((listener) => {
        try { listener(event) } catch (error) {
          if (typeof console !== 'undefined') console.error('[WsManager] listener 异常', error)
        }
      })
    })
  }

  function connect() {
    ensureSubscribed()
    void client.connect().catch((error) => {
      if (typeof console !== 'undefined') console.error('[WsManager] 共享实时连接失败', error)
    })
  }

  function disconnect() {
    if (unsubscribeEvents) unsubscribeEvents()
    unsubscribeEvents = null
  }

  function onNewMessage(listener) {
    ensureSubscribed()
    listeners.add(listener)
    return () => listeners.delete(listener)
  }

  return {
    connect,
    disconnect,
    onNewMessage,
    isActive: () => client.isConnected(),
  }
}

let wsManager = null
if (typeof wx !== 'undefined') {
  const { centrifugeClient } = require('./centrifuge-client')
  wsManager = createWsManager({ client: centrifugeClient })
}

module.exports = {
  createWsManager,
  normalizeMessageChanged,
  wsManager,
}
