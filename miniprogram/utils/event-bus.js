const mittPkg = require('mitt')

const createMitt = typeof mittPkg === 'function' ? mittPkg : mittPkg.default

/**
 * Deduplicating pub/sub wrapper around `mitt`.
 * Matches `Set`-based idempotency when the same listener reference is registered more than once.
 */
function createEventBus() {
  const bus = createMitt()

  function on(event, handler) {
    if (typeof handler !== 'function') return () => {}
    const existing = bus.all.get(event)
    if (!existing || !existing.includes(handler)) {
      bus.on(event, handler)
    }
    return () => {
      bus.off(event, handler)
    }
  }

  function emit(event, payload) {
    bus.emit(event, payload)
  }

  function clear() {
    bus.all.clear()
  }

  return {
    on,
    emit,
    clear,
  }
}

module.exports = {
  createEventBus,
}
