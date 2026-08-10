export interface LatestRequestGuard {
  begin(): number
  isLatest(requestId: number): boolean
  invalidate(): void
}

export function createLatestRequestGuard(): LatestRequestGuard

export function shouldApplyHardwareHistory(input: {
  ok: boolean
  sessionFound: boolean
  awaitingPersistence: boolean
  hasTemporaryMessages: boolean
  messageCount: number
}): boolean
