/**
 * 用户任务领域适配器。
 * 物理连接、鉴权、订阅与重连全部由共享 Centrifuge 客户端负责。
 */

const { createEventBus } = require('./event-bus')

function asRecord(value) {
  return value && typeof value === 'object' && !Array.isArray(value) ? value : {}
}

function stringValue(value) {
  if (value === undefined || value === null) return ''
  return String(value).trim()
}

function normalizeTaskChanged(payload) {
  const envelope = asRecord(payload)
  if (stringValue(envelope.event_type || envelope.eventType) !== 'task.changed') return null
  const data = asRecord(envelope.data)
  const taskId = stringValue(data.task_id || data.taskId || envelope.source_id || envelope.sourceId)
  if (!taskId) return null
  return {
    taskId,
    serviceDomain: stringValue(data.service_domain || data.serviceDomain),
    status: stringValue(data.status),
    stage: stringValue(data.stage),
    traceId: stringValue(data.trace_id || data.traceId || envelope.trace_id || envelope.traceId),
  }
}

function createTaskRealtimeManager(dependencies) {
  const client = dependencies.client
  const bus = createEventBus()
  let unsubscribeEvents = null
  let unsubscribeSync = null

  function ensureSubscribed() {
    if (!unsubscribeEvents) {
      unsubscribeEvents = client.subscribe('tasks', (payload) => {
        const event = normalizeTaskChanged(payload)
        if (!event) return
        bus.emit('task_changed', event)
        bus.emit('sync_required', { reason: 'task.changed', event })
      })
    }
    if (!unsubscribeSync) {
      unsubscribeSync = client.onSyncRequired((signal) => {
        bus.emit('sync_required', signal)
      })
    }
  }

  function connect() {
    ensureSubscribed()
    return client.connect()
  }

  function disconnect() {
    if (unsubscribeEvents) unsubscribeEvents()
    if (unsubscribeSync) unsubscribeSync()
    unsubscribeEvents = null
    unsubscribeSync = null
  }

  function onTaskChanged(listener) {
    ensureSubscribed()
    return bus.on('task_changed', listener)
  }

  function onSyncRequired(listener) {
    ensureSubscribed()
    return bus.on('sync_required', listener)
  }

  return {
    connect,
    disconnect,
    isConnected: () => client.isConnected(),
    onTaskChanged,
    onSyncRequired,
  }
}

let taskRealtimeManager = null
if (typeof wx !== 'undefined') {
  const { centrifugeClient } = require('./centrifuge-client')
  taskRealtimeManager = createTaskRealtimeManager({ client: centrifugeClient })
}

module.exports = {
  createTaskRealtimeManager,
  normalizeTaskChanged,
  taskRealtimeManager,
}
