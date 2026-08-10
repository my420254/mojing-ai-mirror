/**
 * Guards hardware-history refreshes against stale responses and unsafe
 * replacement while the current streamed turn is not yet known to be durable.
 */

function createLatestRequestGuard() {
  let latest = 0
  return {
    begin() {
      latest += 1
      return latest
    },
    isLatest(requestId) {
      return requestId === latest
    },
    invalidate() {
      latest += 1
    },
  }
}

function shouldApplyHardwareHistory(input) {
  if (!input || input.ok !== true || input.sessionFound !== true) return false
  if (input.awaitingPersistence === true) return false
  if (input.hasTemporaryMessages === true && Number(input.messageCount || 0) === 0) return false
  return true
}

module.exports = {
  createLatestRequestGuard,
  shouldApplyHardwareHistory,
}
