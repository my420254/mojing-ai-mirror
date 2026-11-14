import dayjs = require('dayjs')
import type { HardwareDialogueSegment } from '../api/chat'

export const HARDWARE_IDLE_MS = 2 * 60 * 60 * 1000
export const HARDWARE_SEGMENT_KEY_PREFIX = 'hardware-segment:'

export function isHardwarePresentationMessage(message: { msgKey?: string }): boolean {
  const key = String(message.msgKey || '')
  return /^(agent-message:|agent-media:|hw-turn-|hw-stream-|hw-bubble-|hw-user-|hub-hardware-handoff:|hardware-segment:)/.test(key)
}

/** Visible live turn and hidden history are disjoint, even inside an open segment. */
export function hardwareSegmentHistoryView(segment: HardwareDialogueSegment, liveTurnId = '') {
  const excludeLive = Boolean(liveTurnId && segment.latestTurnId === liveTurnId)
  return {
    segmentId: segment.segmentId,
    sessionId: segment.sessionId,
    startedAt: segment.startedAt,
    endedAt: excludeLive ? segment.previousEndedAt : segment.endedAt,
    roundCount: excludeLive ? segment.previousRoundCount : segment.roundCount,
    messageCount: excludeLive ? segment.previousMessageCount : segment.messageCount,
    preview: excludeLive ? segment.previousPreview : segment.preview,
  }
}

export function formatHardwareSegmentTime(start: string, end: string, compact = false): string {
  const a = dayjs(start)
  const b = dayjs(end)
  if (!a.isValid() || !b.isValid()) return ''
  if (compact) return a.format('HH:mm')
  return `${a.format('M月D日 HH:mm')}—${a.isSame(b, 'day') ? '' : `${b.format('M月D日')} `}${b.format('HH:mm')}`
}
