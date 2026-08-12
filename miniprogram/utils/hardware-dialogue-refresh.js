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
  if (input.hasTemporaryMessages === true && input.pendingTurnMatched !== true) return false
  return true
}

function normalizeTurnText(value) {
  return String(value || '').replace(/\s+/g, '').trim()
}

function historyContainsPendingTurn(messages, pendingTurn) {
  if (!pendingTurn) return true
  const rows = Array.isArray(messages) ? messages : []
  const threshold = Number(pendingTurn.startedAt || 0) - 60000
  const recent = rows.filter((row) => !threshold || Number(row && row.sentAtMs || 0) >= threshold)
  const expectedUser = normalizeTurnText(pendingTurn.userText)
  const expectedAssistant = normalizeTurnText(pendingTurn.assistantText)
  const userTexts = recent
    .filter((row) => row && row.role === 'user')
    .map((row) => normalizeTurnText(row.content))
  const assistantText = normalizeTurnText(
    recent
      .filter((row) => row && row.role === 'ai')
      .map((row) => row.content || '')
      .join(''),
  )
  const userMatched = !expectedUser || userTexts.some(
    (value) => value === expectedUser || value.includes(expectedUser) || expectedUser.includes(value),
  )
  const assistantMatched = !expectedAssistant || assistantText.includes(expectedAssistant)
  return userMatched && assistantMatched
}

module.exports = {
  createLatestRequestGuard,
  historyContainsPendingTurn,
  shouldApplyHardwareHistory,
}
