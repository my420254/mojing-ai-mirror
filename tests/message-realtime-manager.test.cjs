const test = require('node:test')
const assert = require('node:assert/strict')

const { createWsManager } = require('../miniprogram/utils/ws-manager.js')

function createClientHarness() {
  let listener = null
  return {
    client: {
      connect: async () => {},
      isConnected: () => true,
      subscribe(kind, next) {
        assert.equal(kind, 'messages')
        listener = next
        return () => { listener = null }
      },
    },
    emit(payload) { listener(payload) },
  }
}

test('messages.changed wakes chat pages through the compatibility interface', async () => {
  const harness = createClientHarness()
  const manager = createWsManager({ client: harness.client })
  const received = []
  manager.onNewMessage((event) => received.push(event))

  manager.connect()
  harness.emit({
    event_type: 'messages.changed',
    trace_id: 'trace-1',
    data: {
      action: 'chat_messages_changed',
      session_id: 'session-1',
      assistant_message_id: 'message-2',
      sync_path: '/api/mojing/messages/sync',
    },
  })

  assert.deepEqual(received, [{
    type: 'NEW_MESSAGE',
    sessionId: 'session-1',
    messageId: 'message-2',
    senderType: 'ai',
    action: 'chat_messages_changed',
    syncPath: '/api/mojing/messages/sync',
    traceId: 'trace-1',
  }])

  harness.emit({
    event_type: 'messages.changed',
    trace_id: 'trace-hw-1',
    data: {
      action: 'hardware_dialogue_changed',
      session_id: 'main:dev-1',
      device_id: 'dev-1',
      message_id: 'hw-msg-1',
      sync_path: '/api/mojing/chat/hardware-segments',
    },
  })

  assert.equal(received.length, 2)
  assert.equal(received[1].messageId, 'hw-msg-1')
  assert.equal(received[1].action, 'hardware_dialogue_changed')
})
