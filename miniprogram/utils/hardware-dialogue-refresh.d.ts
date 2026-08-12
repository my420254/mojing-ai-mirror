export interface LatestRequestGuard {
  begin(): number
  isLatest(requestId: number): boolean
  invalidate(): void
}

export function createLatestRequestGuard(): LatestRequestGuard

export interface PendingHardwareTurn {
  userText?: string
  assistantText?: string
  startedAt?: number
}

export function historyContainsPendingTurn(
  messages: Array<{ role?: string; content?: string; sentAtMs?: number }>,
  pendingTurn?: PendingHardwareTurn | null,
): boolean

export function shouldApplyHardwareHistory(input: {
  ok: boolean
  sessionFound: boolean
  awaitingPersistence: boolean
  hasTemporaryMessages: boolean
  messageCount: number
  pendingTurnMatched?: boolean
}): boolean
