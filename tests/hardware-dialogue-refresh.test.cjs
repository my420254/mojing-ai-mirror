const test = require('node:test')
const assert = require('node:assert/strict')

const {
  createLatestRequestGuard,
  shouldApplyHardwareHistory,
} = require('../miniprogram/utils/hardware-dialogue-refresh.js')

test('only the latest hardware history request may update the page', () => {
  const guard = createLatestRequestGuard()
  const first = guard.begin()
  const second = guard.begin()

  assert.equal(guard.isLatest(first), false)
  assert.equal(guard.isLatest(second), true)

  guard.invalidate()
  assert.equal(guard.isLatest(second), false)
})

test('failed or missing history never replaces visible hardware bubbles', () => {
  assert.equal(shouldApplyHardwareHistory({
    ok: false,
    sessionFound: false,
    awaitingPersistence: false,
    hasTemporaryMessages: true,
    messageCount: 0,
  }), false)
  assert.equal(shouldApplyHardwareHistory({
    ok: true,
    sessionFound: false,
    awaitingPersistence: false,
    hasTemporaryMessages: true,
    messageCount: 0,
  }), false)
})

test('temporary bubbles remain until persistence is confirmed', () => {
  assert.equal(shouldApplyHardwareHistory({
    ok: true,
    sessionFound: true,
    awaitingPersistence: true,
    hasTemporaryMessages: true,
    messageCount: 4,
  }), false)
  assert.equal(shouldApplyHardwareHistory({
    ok: true,
    sessionFound: true,
    awaitingPersistence: false,
    hasTemporaryMessages: true,
    messageCount: 0,
  }), false)
  assert.equal(shouldApplyHardwareHistory({
    ok: true,
    sessionFound: true,
    awaitingPersistence: false,
    hasTemporaryMessages: true,
    messageCount: 4,
  }), true)
})
